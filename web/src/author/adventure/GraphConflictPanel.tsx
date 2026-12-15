import { useId, useState } from "react";

import type {
  GraphEditChange,
  GraphEditConflict,
  GraphEditDependency,
  GraphEditIssue,
  GraphEditReply,
} from "../../lib/api.gen";
import type { StoryNodeV2 } from "./adventureDocument";
import { parseJsonObject, replaceTopLevelJsonId } from "./adventureJsonEdit";
import {
  allowedManualActions,
  allowedManualOutcomes,
  allowedManualTargets,
  coveredMissingTransitions,
  defaultManualAnswer,
  evaluateManualDecisions,
  manualConflictKind,
  type ManualAnswer,
  type ManualAnswers,
} from "./graphEditDecisions";

const STATUS_LABELS: Record<GraphEditReply["status"], string> = {
  analyzed: "Связи проверены",
  needs_clarification: "Нужны уточнения",
  scope_conflict: "Конфликт области",
  validation_failed: "Ошибки проверки",
  no_changes: "Изменений нет",
  ready: "Готово к применению",
  stale: "Ответ устарел",
};

const CHANGE_LABELS: Record<string, string> = {
  approach_added: "Добавлен способ",
  approach_removed: "Удалён способ",
  approach_changed: "Изменён способ",
  approach_moved: "Перемещён способ",
  fallback_added: "Добавлен fallback",
  fallback_removed: "Удалён fallback",
  fallback_changed: "Изменён fallback",
  unmatched_changed: "Изменён блок $unmatched",
  node_field_changed: "Изменено поле узла",
};

const DEPENDENCY_KIND_LABELS: Record<string, string> = {
  incoming_transition: "Входящий переход",
  outgoing_transition: "Исходящий переход",
  clue_source: "Источник улики",
  clue_effect: "Эффект улики",
  route_step: "Шаг маршрута",
  retry_reference: "Повтор (retry)",
  reachability: "Достижимость",
};

const DEPENDENCY_STATUS_LABELS: Record<string, string> = {
  unchanged: "Без изменений",
  changed: "Затронуто",
  missing: "Отсутствует",
  added: "Добавлено",
};

const ACTION_LABELS: Record<string, string> = {
  use_selected_node_id: "Использовать ID выбранного узла",
  edit_in_document: "Изменить в режиме «Документ целиком»",
  manual_review: "Проверить вручную",
  fix_node_text: "Исправить JSON узла",
  fix_duplicates: "Убрать дубли",
  rebind_transition: "Переназначить переход",
  add_transition: "Добавить переход",
  rebind_clue_source: "Переназначить источник улики",
  rebind_route_step: "Переназначить шаг маршрута",
  fix_validation: "Исправить ошибку проверки",
};

const ISSUE_CODE_LABELS: Record<string, string> = {
  text_syntax: "Синтаксическая ошибка",
  text_empty: "Пустой текст узла",
  text_too_large: "Текст слишком большой",
  text_unsafe_number: "Недопустимое число",
  text_duplicate_keys: "Повторяющиеся ключи",
  text_not_object: "Нужен JSON-объект",
  text_lone_surrogate: "Некорректный Unicode",
  text_too_deep: "Слишком глубокая вложенность",
  schema_invalid: "Ошибка схемы",
  validation: "Ошибка проверки",
};

function displayId(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === undefined) return "(нет id)";
  return JSON.stringify(value) ?? String(value);
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function hasOwn(value: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(value, key);
}

export type NodeIdConflictView = {
  selectedId: string;
  selectedIdLabel: string;
  proposedId: unknown;
  proposedLabel: string;
  fix:
    | { available: true; nextText: string }
    | { available: false; reason: string; kindMismatch: boolean };
};

/**
 * Единственное действие правки PR 2: перенести ID выбранного узла в текст.
 * Возвращает null для остальных конфликтов. Ничего не применяет к документу.
 */
export function describeNodeIdConflict(
  conflict: GraphEditConflict,
  rawText: string,
  selectedNodeId: string,
  selectedKind: StoryNodeV2["kind"],
): NodeIdConflictView | null {
  if (conflict.code !== "node_id_mismatch") return null;
  const entity = conflict.entity ?? {};
  const details = conflict.details ?? {};
  const selectedRaw = selectedIdFrom(entity, details);
  const proposedRaw = hasOwn(entity, "proposed_node_id")
    ? entity.proposed_node_id
    : details.proposed_node_id;
  const selectedId = typeof selectedRaw === "string" ? selectedRaw : "";
  const selectedIdLabel = typeof selectedRaw === "string" ? selectedRaw : displayId(selectedRaw);
  const proposedLabel = displayId(proposedRaw);
  const base = { selectedId, selectedIdLabel, proposedId: proposedRaw, proposedLabel };

  if (conflict.action !== "use_selected_node_id") {
    return {
      ...base,
      fix: {
        available: false,
        kindMismatch: false,
        reason: "Сервер не предложил безопасное действие для этого конфликта.",
      },
    };
  }
  if (!selectedId || selectedId !== selectedNodeId) {
    return {
      ...base,
      fix: {
        available: false,
        kindMismatch: false,
        reason: "ID выбранного узла в ответе не совпадает с текущим выбранным узлом.",
      },
    };
  }
  if (proposedRaw === selectedNodeId) {
    return {
      ...base,
      fix: {
        available: false,
        kindMismatch: false,
        reason: "ID в тексте уже совпадает с выбранным узлом.",
      },
    };
  }
  const parsed = parseJsonObject(rawText);
  if (!parsed.value) {
    return {
      ...base,
      fix: {
        available: false,
        kindMismatch: false,
        reason: "Не удалось безопасно разобрать JSON узла, чтобы изменить только поле id.",
      },
    };
  }
  if (parsed.value.kind !== selectedKind) {
    const actualKind = displayId(parsed.value.kind);
    return {
      ...base,
      fix: {
        available: false,
        kindMismatch: true,
        reason:
          `Тип узла в тексте «${actualKind}» не совпадает с выбранным «${selectedKind}». ` +
          "В режиме связей kind не меняется; откройте «Документ целиком».",
      },
    };
  }
  const replaced = replaceTopLevelJsonId(rawText, selectedNodeId);
  if (!replaced.ok) {
    return {
      ...base,
      fix: { available: false, kindMismatch: false, reason: replaced.message },
    };
  }
  return { ...base, fix: { available: true, nextText: replaced.text } };
}

function selectedIdFrom(
  entity: Record<string, unknown>,
  details: Record<string, unknown>,
): unknown {
  if (hasOwn(entity, "selected_node_id") && entity.selected_node_id !== undefined) {
    return entity.selected_node_id;
  }
  return details.selected_node_id;
}

function changeLabel(change: GraphEditChange): string {
  return CHANGE_LABELS[change.kind] ?? `Изменение (${change.kind})`;
}

function dependencyDescription(dependency: GraphEditDependency): string {
  const details = dependency.details ?? {};
  if (dependency.kind === "outgoing_transition" || dependency.kind === "incoming_transition") {
    const trigger =
      details.trigger && typeof details.trigger === "object" && !Array.isArray(details.trigger)
        ? (details.trigger as Record<string, unknown>)
        : {};
    const transitionId = asString(details.transition_id) ?? dependency.key.replace(/^transition:/, "");
    const approachId = asString(details.approach_id) ?? asString(trigger.approach_id);
    const outcome = asString(details.outcome) ?? asString(trigger.outcome);
    const from = asString(details.from_node_id);
    const to = asString(details.to_node_id);
    const parts = [`Переход ${transitionId}`];
    if (from || to) parts.push(`${from ?? "?"} → ${to ?? "?"}`);
    if (approachId) parts.push(`способ ${approachId}`);
    if (outcome) parts.push(`исход ${outcome}`);
    if (details.from_turn !== undefined || details.to_turn !== undefined) {
      parts.push(`ходы ${String(details.from_turn ?? "?")} → ${String(details.to_turn ?? "?")}`);
    }
    return parts.join(", ");
  }
  if (dependency.kind === "clue_source") {
    const clueId = asString(details.clue_id) ?? "?";
    const approachId = asString(details.approach_id) ?? "?";
    const before = asStringArray(details.outcomes_with_reveal_before).join(", ") || "нет";
    const after = asStringArray(details.outcomes_with_reveal_after).join(", ") || "нет";
    return `Улика ${clueId}, способ ${approachId}; раскрытие: ${before} → ${after}`;
  }
  if (dependency.kind === "clue_effect") {
    const clueId = asString(details.clue_id) ?? "?";
    const approachId = asString(details.approach_id) ?? "?";
    const outcome = asString(details.outcome);
    const effectKind = asString(details.effect_kind) ?? "?";
    return (
      `Улика ${clueId}, способ ${approachId}` +
      `${outcome ? `, исход ${outcome}` : ""}, эффект ${effectKind}`
    );
  }
  if (dependency.kind === "route_step") {
    return (
      `Задача ${asString(details.task_id) ?? "?"}, маршрут ${asString(details.route_id) ?? "?"}, ` +
      `способ ${asString(details.approach_id) ?? "?"}`
    );
  }
  if (dependency.kind === "retry_reference") {
    const retry = `${asString(details.retry_node_id) ?? "?"}/${asString(details.retry_approach_id) ?? "?"}`;
    const source = `${asString(details.source_node_id) ?? "?"}/${asString(details.source_approach_id) ?? "?"}`;
    const parts = [`Повтор ${retry} → ${source}`];
    if (details.retry_difficulty !== undefined || details.source_difficulty !== undefined) {
      parts.push(
        `сложность ${String(details.retry_difficulty ?? "?")} / ${String(details.source_difficulty ?? "?")}`,
      );
    }
    if (typeof details.failure_link === "boolean") {
      parts.push(details.failure_link ? "failure-переход есть" : "failure-перехода нет");
    }
    return parts.join(", ");
  }
  if (dependency.kind === "reachability") {
    const id =
      asString(details.ending_id) ?? asString(details.node_id) ?? dependency.node_id ?? "?";
    const before =
      typeof details.reachable_before === "boolean"
        ? details.reachable_before ? "да" : "нет"
        : "?";
    const after =
      typeof details.reachable_after === "boolean"
        ? details.reachable_after ? "да" : "нет"
        : "?";
    return `Узел ${id}: структурно достижим ${before} → ${after}`;
  }
  return "";
}

function allowedList(allowed: Record<string, unknown> | undefined, kind: "actions" | "outcomes" | "targets"): string[] {
  if (!allowed) return [];
  const raw = allowed[kind];
  if (!Array.isArray(raw)) return [];
  if (kind === "outcomes") {
    return raw.filter((item): item is string => typeof item === "string");
  }
  const items: string[] = [];
  for (const item of raw) {
    if (typeof item === "string") {
      items.push(item);
      continue;
    }
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const record = item as Record<string, unknown>;
    if (kind === "actions") {
      const approachId = asString(record.approach_id);
      const nodeId = asString(record.node_id);
      if (approachId) items.push(nodeId ? `${approachId} (узел ${nodeId})` : approachId);
    } else {
      const nodeId = asString(record.node_id);
      if (nodeId) items.push(nodeId);
    }
  }
  return items;
}

function AllowedSummary({ allowed }: { allowed: Record<string, unknown> | undefined }) {
  const actions = allowedList(allowed, "actions");
  const outcomes = allowedList(allowed, "outcomes");
  const targets = allowedList(allowed, "targets");
  if (actions.length === 0 && outcomes.length === 0 && targets.length === 0) return null;
  return (
    <div className="min-w-0 space-y-0.5 text-[11px] text-ink-2">
      {actions.length > 0 && <p className="break-all">Допустимые действия: {actions.join(", ")}</p>}
      {outcomes.length > 0 && <p className="break-words">Допустимые исходы: {outcomes.join(", ")}</p>}
      {targets.length > 0 && <p className="break-all">Допустимые цели: {targets.join(", ")}</p>}
    </div>
  );
}

function IssueList({ issues }: { issues: GraphEditIssue[] }) {
  return (
    <ul className="max-h-64 space-y-1 overflow-y-auto pr-1">
      {issues.map((issue) => (
        <li key={`${issue.code}:${issue.key}`} className="min-w-0 rounded-lg border border-line bg-surface px-2 py-1.5 text-xs">
          <p className="break-words font-medium text-ink">
            {ISSUE_CODE_LABELS[issue.code] ?? issue.code}
            {issue.path && (
              <>
                {" · "}
                <code className="break-all font-normal">{issue.path}</code>
              </>
            )}
          </p>
          <p className="break-words text-ink-2">{issue.message}</p>
          {issue.action && (
            <p className="break-words text-[11px] text-muted">
              Действие: {ACTION_LABELS[issue.action] ?? issue.action}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

const NEW_ENDING = "__new_ending__";

function effectiveManualAnswers(
  conflicts: GraphEditConflict[],
  answers: ManualAnswers,
  optionGroups?: GraphEditReply["option_groups"],
): ManualAnswers {
  const result: ManualAnswers = { ...answers };
  for (const conflict of conflicts) {
    if (manualConflictKind(conflict) === "unsupported") continue;
    if (!result[conflict.key]) result[conflict.key] = defaultManualAnswer(conflict, optionGroups);
  }
  return result;
}

function TargetFields({
  conflict,
  optionGroups,
  answer,
  onChange,
}: {
  conflict: GraphEditConflict;
  optionGroups?: GraphEditReply["option_groups"];
  answer: ManualAnswer;
  onChange: (patch: ManualAnswer) => void;
}) {
  const targets = allowedManualTargets(conflict, optionGroups);
  const value = answer.targetMode === "new_ending" ? NEW_ENDING : answer.targetNodeId ?? "";
  return (
    <>
      <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
        Цель
        <select
          value={value}
          onChange={(event) => {
            const next = event.target.value;
            if (next === NEW_ENDING) onChange({ targetMode: "new_ending" });
            else onChange({ targetMode: "existing", targetNodeId: next });
          }}
          className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
        >
          <option value="" disabled>Выберите цель</option>
          {targets.map((target) => (
            <option key={target.nodeId} value={target.nodeId}>{target.nodeId}</option>
          ))}
          <option value={NEW_ENDING}>Новый финал</option>
        </select>
      </label>
      {answer.targetMode === "new_ending" && (
        <div className="grid min-w-0 gap-1 sm:grid-cols-2">
          <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
            ID нового финала
            <input
              type="text"
              value={answer.newEndingId ?? ""}
              onChange={(event) => onChange({ newEndingId: event.target.value })}
              className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
            />
          </label>
          <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
            Название нового финала
            <input
              type="text"
              value={answer.newEndingTitle ?? ""}
              onChange={(event) => onChange({ newEndingTitle: event.target.value })}
              className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
            />
          </label>
          <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
            Описание нового финала
            <textarea
              rows={2}
              value={answer.newEndingDescription ?? ""}
              onChange={(event) => onChange({ newEndingDescription: event.target.value })}
              className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
            />
          </label>
          <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
            Ветка нового финала
            <input
              type="text"
              value={answer.newEndingBranchId ?? ""}
              onChange={(event) => onChange({ newEndingBranchId: event.target.value })}
              className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
            />
          </label>
        </div>
      )}
    </>
  );
}

function ChoiceSelect({
  label,
  value,
  options,
  placeholder,
  onChange,
}: {
  label: string;
  value: string;
  options: string[];
  placeholder: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
      {label}
      <select
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
      >
        <option value="" disabled>{placeholder}</option>
        {options.map((option) => (
          <option key={option} value={option}>{option}</option>
        ))}
      </select>
    </label>
  );
}

function ConflictManualForm({
  conflict,
  optionGroups,
  answer,
  onChange,
  idPrefix,
  snapshot,
  rawText,
  closesExit,
}: {
  conflict: GraphEditConflict;
  optionGroups?: GraphEditReply["option_groups"];
  answer: ManualAnswer;
  onChange: (patch: ManualAnswer) => void;
  idPrefix: string;
  snapshot: string;
  rawText: string;
  closesExit?: { approachId: string; outcome: string };
}) {
  const kind = manualConflictKind(conflict);
  if (kind === "unsupported") {
    return (
      <p className="text-[11px] text-ink-2">
        Для этого конфликта нет ручного решения в режиме связей — откройте «Документ целиком».
      </p>
    );
  }
  const actionEntries = allowedManualActions(conflict, optionGroups);
  const actions = actionEntries.map((item) => item.approachId);
  const selectedAction = actionEntries.find((item) => item.approachId === answer.approachId);
  const rawOutcomes = allowedManualOutcomes(conflict);
  const outcomes =
    selectedAction && selectedAction.outcomes.length > 0
      ? rawOutcomes.filter((item) => selectedAction.outcomes.includes(item))
      : rawOutcomes;
  return (
    <div className="min-w-0 space-y-1.5 rounded border border-line bg-raised px-2 py-2">
      <p className="font-medium text-ink">Ручное решение</p>
      {kind === "add_transition" && (
        <>
          <label className="grid min-w-0 gap-0.5 text-[11px] text-muted">
            ID перехода
            <input
              type="text"
              value={answer.transitionId ?? ""}
              onChange={(event) => onChange({ transitionId: event.target.value })}
              className="field w-full min-w-0 max-w-full px-2 py-1 text-xs"
            />
          </label>
          <TargetFields conflict={conflict} optionGroups={optionGroups} answer={answer} onChange={onChange} />
        </>
      )}
      {kind === "rebind_transition" && (
        <>
          {closesExit && (
            <p className="break-words text-[11px] text-ink-2">
              Перепривязка закроет отсутствующий выход: способ{" "}
              <code className="break-all">{closesExit.approachId}</code>, исход{" "}
              <code>{closesExit.outcome}</code> — отдельный переход добавлять не нужно.
            </p>
          )}
          <fieldset className="space-y-1">
            <legend className="text-[11px] text-muted">Действие с переходом</legend>
            <label className="flex items-center gap-1 text-xs">
              <input
                type="radio"
                name={`${idPrefix}-transition-mode-${conflict.key}`}
                checked={(answer.mode ?? "rebind") !== "remove"}
                onChange={() => onChange({ mode: "rebind" })}
              />
              Переназначить переход
            </label>
            <label className="flex items-center gap-1 text-xs">
              <input
                type="radio"
                name={`${idPrefix}-transition-mode-${conflict.key}`}
                checked={answer.mode === "remove"}
                onChange={() => onChange({ mode: "remove" })}
              />
              Удалить переход
            </label>
          </fieldset>
          {(answer.mode ?? "rebind") !== "remove" && (
            <>
              <ChoiceSelect
                label="Способ"
                value={answer.approachId ?? ""}
                options={actions}
                placeholder="Выберите способ"
                onChange={(approachId) => onChange({ approachId })}
              />
              <ChoiceSelect
                label="Исход"
                value={answer.outcome ?? ""}
                options={outcomes}
                placeholder="Выберите исход"
                onChange={(outcome) => onChange({ outcome })}
              />
              <TargetFields conflict={conflict} optionGroups={optionGroups} answer={answer} onChange={onChange} />
            </>
          )}
        </>
      )}
      {kind === "rebind_clue_source" && (
        <>
          <ChoiceSelect
            label="Способ"
            value={answer.approachId ?? ""}
            options={actions}
            placeholder="Выберите способ"
            onChange={(approachId) => onChange({ approachId })}
          />
          <ChoiceSelect
            label="Исход"
            value={answer.outcome ?? ""}
            options={outcomes}
            placeholder="Выберите исход"
            onChange={(outcome) => onChange({ outcome })}
          />
          <label className="flex items-start gap-1 text-xs">
            <input
              type="checkbox"
              checked={
                answer.allowAddEffect === true &&
                Boolean(answer.approachId) &&
                Boolean(answer.outcome) &&
                answer.allowAddEffectApproachId === answer.approachId &&
                answer.allowAddEffectOutcome === answer.outcome &&
                answer.allowAddEffectSnapshot === snapshot &&
                (answer.allowAddEffectText === undefined || answer.allowAddEffectText === rawText)
              }
              onChange={(event) =>
                event.target.checked
                  ? onChange({
                      allowAddEffect: true,
                      allowAddEffectApproachId: answer.approachId ?? "",
                      allowAddEffectOutcome: answer.outcome ?? "",
                      allowAddEffectSnapshot: snapshot,
                      allowAddEffectText: rawText,
                    })
                  : onChange({
                      allowAddEffect: false,
                      allowAddEffectApproachId: undefined,
                      allowAddEffectOutcome: undefined,
                      allowAddEffectSnapshot: undefined,
                      allowAddEffectText: undefined,
                    })
              }
            />
            <span>
              Разрешить добавить эффект раскрытия улики для способа{" "}
              <code className="break-all">{answer.approachId || "—"}</code>, исход{" "}
              <code>{answer.outcome || "—"}</code>
            </span>
          </label>
        </>
      )}
      {kind === "rebind_route_step" && (
        <ChoiceSelect
          label="Способ"
          value={answer.approachId ?? ""}
          options={actions}
          placeholder="Выберите способ"
          onChange={(approachId) => onChange({ approachId })}
        />
      )}
    </div>
  );
}

/**
 * Немодальная панель зависимостей под редактором JSON.
 * Показывает анализ, а при переданных обработчиках — встроенную форму ручных решений.
 */
export default function GraphConflictPanel({
  nodeId,
  turn,
  rawText,
  nodeKind,
  reply,
  onApplySelectedNodeId,
  answers,
  onAnswersChange,
  onCheckManual,
  checking = false,
}: {
  nodeId: string;
  turn: number | null;
  rawText: string;
  nodeKind: StoryNodeV2["kind"];
  reply: GraphEditReply;
  onApplySelectedNodeId: (nextText: string, expectedText: string) => { ok: boolean; message?: string };
  answers?: ManualAnswers;
  onAnswersChange?: (answers: ManualAnswers) => void;
  onCheckManual?: () => void;
  checking?: boolean;
}) {
  const [actionError, setActionError] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const optionPrefix = useId();
  const contentId = useId();
  const statusId = useId();
  const statusLabel = STATUS_LABELS[reply.status] ?? reply.status;
  const changes = reply.changes ?? [];
  const dependencies = reply.dependencies ?? [];
  const conflicts = reply.conflicts ?? [];
  const optionGroups = reply.option_groups;
  const groups = Object.entries(optionGroups ?? {});
  const groupNumbers = new Map(groups.map(([key], index) => [key, index + 1]));
  const issues = reply.issues ?? [];
  const relatedIssues = issues.filter(
    (issue) => issue.related !== false && issue.details?.baseline !== true,
  );
  const oldIssues = issues.filter(
    (issue) => issue.related === false || issue.details?.baseline === true,
  );
  const manualEnabled = Boolean(answers && onAnswersChange && onCheckManual);
  const effectiveAnswers = manualEnabled
    ? effectiveManualAnswers(conflicts, answers!, optionGroups)
    : {};
  const manualIssues = manualEnabled
    ? evaluateManualDecisions(conflicts, effectiveAnswers, dependencies, optionGroups, reply.snapshot, rawText).issues
    : [];
  const manualIssueByConflict = new Map<string, string>();
  for (const issue of manualIssues) {
    if (!manualIssueByConflict.has(issue.conflictKey)) {
      manualIssueByConflict.set(issue.conflictKey, issue.message);
    }
  }
  const coveredMissing = manualEnabled
    ? coveredMissingTransitions(conflicts, effectiveAnswers, dependencies, optionGroups, reply.snapshot, rawText)
    : {};
  const closingExitByConflict: Record<string, { approachId: string; outcome: string }> = {};
  for (const [missingKey, transitionId] of Object.entries(coveredMissing)) {
    const missing = conflicts.find((item) => item.key === missingKey);
    const entity = missing?.entity ?? {};
    const approachId = asString(entity.approach_id);
    const outcome = asString(entity.outcome);
    if (!approachId || !outcome) continue;
    for (const conflict of conflicts) {
      if (
        manualConflictKind(conflict) === "rebind_transition" &&
        asString(conflict.entity?.transition_id) === transitionId
      ) {
        closingExitByConflict[conflict.key] = { approachId, outcome };
      }
    }
  }
  const manualBlocked = manualIssues.length > 0;

  return (
    <section
      aria-label="Проверка связей узла"
      className="min-w-0 max-w-full space-y-3 rounded-xl border border-line bg-raised p-3 text-sm"
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <h3 className="min-w-0 break-words font-heading text-sm text-ink">Проверка связей</h3>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="break-words rounded bg-surface px-2 py-0.5 text-[11px] text-ink-2">{statusLabel}</span>
          <button
            type="button"
            aria-expanded={!collapsed}
            aria-controls={contentId}
            onClick={() => setCollapsed((prev) => !prev)}
            className="btn px-2.5 py-1 text-xs"
          >
            {collapsed ? "Развернуть панель" : "Свернуть панель"}
          </button>
        </div>
      </div>
      <p id={statusId} role="status" className="min-w-0 break-words text-xs text-muted">
        Узел <code className="break-all text-ink-2">{nodeId}</code>
        {turn !== null && <> · Ход {turn}</>} · Статус: {statusLabel}
        {checking && <> · Проверяем изменения…</>}
        {manualEnabled && manualBlocked && (
          <> · Ручная проверка недоступна: {manualIssues.map((issue) => issue.message).join("; ")}</>
        )}
      </p>

      <div id={contentId} hidden={collapsed} className={collapsed ? "hidden" : "min-w-0 space-y-3"}>
      {changes.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">Авторские изменения</h4>
          <ul className="max-h-64 space-y-1 overflow-y-auto pr-1">
            {changes.map((change) => (
              <li key={`${change.key}:${change.kind}`} className="min-w-0 rounded-lg border border-line bg-surface px-2 py-1.5 text-xs">
                <p className="break-words font-medium text-ink">
                  {changeLabel(change)}
                  {change.approach_id && <> · способ <code className="break-all">{change.approach_id}</code></>}
                  {change.fields && change.fields.length > 0 && (
                    <> · {change.fields.join(", ")}</>
                  )}
                </p>
                {change.path && (
                  <p className="break-words text-[11px] text-muted">Путь: <code className="break-all">{change.path}</code></p>
                )}
                <p className="break-words text-[11px] text-muted">Ключ: <code className="break-all">{change.key}</code></p>
              </li>
            ))}
          </ul>
        </section>
      )}

      {conflicts.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">Конфликты и причины</h4>
          <ul className="max-h-96 space-y-1.5 overflow-y-auto pr-1">
            {conflicts.map((conflict) => {
              const idView = describeNodeIdConflict(conflict, rawText, nodeId, nodeKind);
              const groupNumber = conflict.option_group ? groupNumbers.get(conflict.option_group) : undefined;
              return (
                <li
                  key={`${conflict.code}:${conflict.key}`}
                  className="min-w-0 space-y-1 rounded-lg border border-line bg-surface px-2 py-1.5 text-xs"
                >
                  <p className="break-words text-ink">{conflict.message}</p>
                  <p className="break-words text-[11px] text-muted">
                    Ключ: <code className="break-all">{conflict.key}</code>
                    {conflict.path && <> · Путь: <code className="break-all">{conflict.path}</code></>}
                  </p>
                  <p className="break-words text-[11px] text-ink-2">
                    Действие: {ACTION_LABELS[conflict.action] ?? conflict.action}
                  </p>
                  <AllowedSummary allowed={conflict.allowed} />
                  {groupNumber !== undefined && (
                    <a className="inline-block break-words text-[11px] text-ink-2 underline" href={`#${optionPrefix}-options-${groupNumber}`}>
                      Смотреть способы и цели · набор {groupNumber}
                    </a>
                  )}
                  {idView && (
                    <div className="min-w-0 space-y-1 rounded border border-line bg-raised px-2 py-1.5">
                      <p className="break-words">
                        Выбранный узел: <code className="break-all">{idView.selectedIdLabel}</code>
                        {" · "}
                        В тексте: <code className="break-all">{idView.proposedLabel}</code>
                      </p>
                      {idView.fix.available ? (
                        <button
                          type="button"
                          onClick={() => {
                            const result = onApplySelectedNodeId(idView.fix.available ? idView.fix.nextText : rawText, rawText);
                            if (!result.ok) {
                              setActionError(result.message ?? "Не удалось изменить поле id.");
                            } else {
                              setActionError(null);
                            }
                          }}
                          className="btn px-2.5 py-1 text-xs"
                        >
                          Использовать ID выбранного узла
                        </button>
                      ) : (
                        <p role="status" className="break-words text-[11px] text-ink-2">{idView.fix.reason}</p>
                      )}
                    </div>
                  )}
                  {manualEnabled && !coveredMissing[conflict.key] && (
                    <ConflictManualForm
                      conflict={conflict}
                      optionGroups={optionGroups}
                      answer={{ ...defaultManualAnswer(conflict, optionGroups), ...(effectiveAnswers[conflict.key] ?? {}) }}
                      idPrefix={optionPrefix}
                      snapshot={reply.snapshot}
                      rawText={rawText}
                      closesExit={closingExitByConflict[conflict.key]}
                      onChange={(patch) => {
                        const current: ManualAnswer = {
                          ...defaultManualAnswer(conflict, optionGroups),
                          ...(effectiveAnswers[conflict.key] ?? {}),
                          ...patch,
                        };
                        if (
                          manualConflictKind(conflict) === "rebind_clue_source" &&
                          (current.allowAddEffect !== true ||
                            !current.approachId ||
                            !current.outcome ||
                            current.allowAddEffectApproachId !== current.approachId ||
                            current.allowAddEffectOutcome !== current.outcome ||
                            current.allowAddEffectSnapshot !== reply.snapshot ||
                            (current.allowAddEffectText !== undefined && current.allowAddEffectText !== rawText))
                        ) {
                          delete current.allowAddEffectApproachId;
                          delete current.allowAddEffectOutcome;
                          delete current.allowAddEffectSnapshot;
                          delete current.allowAddEffectText;
                          current.allowAddEffect = false;
                        }
                        onAnswersChange?.({ ...effectiveAnswers, [conflict.key]: current });
                      }}
                    />
                  )}
                  {manualEnabled && coveredMissing[conflict.key] && (
                    <p role="status" className="break-words text-[11px] text-ink-2">
                      Этот отсутствующий выход закроет перепривязка перехода{" "}
                      <code className="break-all">{coveredMissing[conflict.key]}</code> — отдельное добавление
                      не потребуется.
                    </p>
                  )}
                  {manualEnabled && manualIssueByConflict.has(conflict.key) && (
                    <p role="alert" className="break-words text-[11px] text-bad">
                      {manualIssueByConflict.get(conflict.key)}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {groups.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">Допустимые варианты</h4>
          <div className="max-h-64 space-y-1 overflow-y-auto pr-1">
            {groups.map(([key, group], index) => (
              <div key={key} className="min-w-0 break-words rounded-lg border border-line bg-surface px-2 py-1.5 text-xs">
                <h5 id={`${optionPrefix}-options-${index + 1}`} tabIndex={-1} className="font-medium text-ink">
                  Набор {index + 1}
                </h5>
                <AllowedSummary allowed={group} />
              </div>
            ))}
          </div>
        </section>
      )}

      {dependencies.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">Зависимости и связи</h4>
          <ul className="max-h-72 space-y-1 overflow-y-auto pr-1">
            {dependencies.map((dependency) => {
              const summary = dependencyDescription(dependency);
              return (
                <li key={dependency.key} className="min-w-0 space-y-0.5 rounded-lg border border-line bg-surface px-2 py-1.5 text-xs">
                  <p className="break-words font-medium text-ink">
                    {DEPENDENCY_KIND_LABELS[dependency.kind] ?? dependency.kind}
                    {" · "}
                    {DEPENDENCY_STATUS_LABELS[dependency.status] ?? dependency.status}
                  </p>
                  {summary && <p className="break-words text-ink-2">{summary}</p>}
                  <p className="break-words text-[11px] text-muted">
                    Ключ: <code className="break-all">{dependency.key}</code>
                  </p>
                  {dependency.path && (
                    <p className="break-words text-[11px] text-muted">
                      Путь: <code className="break-all">{dependency.path}</code>
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {relatedIssues.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">Ошибки по правке</h4>
          <IssueList issues={relatedIssues} />
        </section>
      )}

      {oldIssues.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">Старые посторонние ошибки</h4>
          <p className="break-words text-[11px] text-muted">Эти ошибки были в документе до правки и не относятся к выбранному узлу.</p>
          <IssueList issues={oldIssues} />
        </section>
      )}

      {manualEnabled && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onCheckManual}
            disabled={checking || manualBlocked}
            aria-describedby={checking || manualBlocked ? statusId : undefined}
            title={
              checking
                ? "Проверка решений уже идёт."
                : manualBlocked
                  ? manualIssues.map((issue) => issue.message).join("; ")
                  : undefined
            }
            className="btn px-3 py-1.5 text-xs"
          >
            Проверить и показать изменения
          </button>
        </div>
      )}

      {actionError && (
        <p role="alert" className="break-words text-xs text-bad">{actionError}</p>
      )}
      </div>
    </section>
  );
}
