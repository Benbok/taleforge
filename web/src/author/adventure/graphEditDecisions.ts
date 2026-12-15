import type {
  ActionReference,
  AddTransitionDecision,
  ApproachTrigger,
  ExpectedTransition,
  GraphEditConflict,
  GraphEditDependency,
  GraphEditReply,
  RebindClueSourceDecision,
  RebindRouteStepDecision,
  RebindTransitionDecision,
  RemoveTransitionDecision,
} from "../../lib/api.gen";

export type ManualDecision =
  | AddTransitionDecision
  | RebindTransitionDecision
  | RemoveTransitionDecision
  | RebindRouteStepDecision
  | RebindClueSourceDecision;

export type ManualTransitionMode = "rebind" | "remove";
export type ManualTargetMode = "existing" | "new_ending";

export type ManualAnswer = {
  mode?: ManualTransitionMode;
  transitionId?: string;
  approachId?: string;
  outcome?: string;
  targetMode?: ManualTargetMode;
  targetNodeId?: string;
  newEndingId?: string;
  newEndingTitle?: string;
  newEndingDescription?: string;
  newEndingBranchId?: string;
  allowAddEffect?: boolean;
  /** Пара «способ + исход», для которой автор дал согласие на эффект улики. */
  allowAddEffectApproachId?: string;
  allowAddEffectOutcome?: string;
  /** Снимок и текст, для которых выдано согласие; при смене они не действуют. */
  allowAddEffectSnapshot?: string;
  allowAddEffectText?: string;
};

export type ManualAnswers = Record<string, ManualAnswer>;

export type NodeGraphEditAnswers = {
  text: string;
  answers: ManualAnswers;
};

export type GraphEditAnswersByNode = Record<string, NodeGraphEditAnswers>;

export type ManualConflictKind =
  | "add_transition"
  | "rebind_transition"
  | "rebind_clue_source"
  | "rebind_route_step"
  | "unsupported";

export type ManualAllowedAction = {
  approachId: string;
  nodeId?: string;
  outcomes: string[];
};

export type ManualAllowedTarget = {
  nodeId: string;
  turn?: number;
  kind?: string;
};

export type ManualDecisionIssue = {
  conflictKey: string;
  message: string;
};

export type ManualDecisionsResult = {
  decisions: ManualDecision[];
  issues: ManualDecisionIssue[];
};

const ID_PATTERN = /^[a-z][a-z0-9_-]*$/;
const MAX_ID_LENGTH = 128;

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const result: string[] = [];
  for (const item of value) {
    if (typeof item === "string" && !result.includes(item)) result.push(item);
  }
  return result;
}

export function manualConflictKind(conflict: GraphEditConflict): ManualConflictKind {
  switch (conflict.code) {
    case "missing_transition":
      return "add_transition";
    case "transition_missing_action":
    case "transition_outcome_invalid":
    case "transition_trigger_invalid":
      return "rebind_transition";
    case "clue_source_missing_action":
    case "clue_source_not_revealed":
    case "clue_effect_outcome_changed":
      return "rebind_clue_source";
    case "route_step_missing_action":
      return "rebind_route_step";
    default:
      return "unsupported";
  }
}

export function resolveConflictAllowed(
  conflict: GraphEditConflict,
  optionGroups?: GraphEditReply["option_groups"],
): Record<string, unknown> {
  const allowed = asRecord(conflict.allowed);
  const groupKey = asString(conflict.option_group);
  const group = groupKey && optionGroups ? asRecord(optionGroups[groupKey]) : null;
  if (!group) return allowed;
  const actions = Array.isArray(allowed.actions) && allowed.actions.length > 0
    ? allowed.actions
    : group.actions;
  const targets = Array.isArray(allowed.targets) && allowed.targets.length > 0
    ? allowed.targets
    : group.targets;
  return {
    ...allowed,
    ...(actions !== undefined ? { actions } : {}),
    ...(targets !== undefined ? { targets } : {}),
  };
}

export function allowedManualActions(
  conflict: GraphEditConflict,
  optionGroups?: GraphEditReply["option_groups"],
): ManualAllowedAction[] {
  const raw = resolveConflictAllowed(conflict, optionGroups).actions;
  if (!Array.isArray(raw)) return [];
  const result: ManualAllowedAction[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (typeof item === "string") {
      if (!item || seen.has(item)) continue;
      seen.add(item);
      result.push({ approachId: item, outcomes: [] });
      continue;
    }
    const record = asRecord(item);
    const approachId = asString(record.approach_id);
    if (!approachId || seen.has(approachId)) continue;
    seen.add(approachId);
    const nodeId = asString(record.node_id);
    result.push({
      approachId,
      ...(nodeId ? { nodeId } : {}),
      outcomes: stringList(record.outcomes),
    });
  }
  return result;
}

export function allowedManualOutcomes(conflict: GraphEditConflict): string[] {
  return stringList(asRecord(conflict.allowed).outcomes);
}

export function allowedManualTargets(
  conflict: GraphEditConflict,
  optionGroups?: GraphEditReply["option_groups"],
): ManualAllowedTarget[] {
  const raw = resolveConflictAllowed(conflict, optionGroups).targets;
  if (!Array.isArray(raw)) return [];
  const result: ManualAllowedTarget[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (typeof item === "string") {
      if (!item || seen.has(item)) continue;
      seen.add(item);
      result.push({ nodeId: item });
      continue;
    }
    const record = asRecord(item);
    const nodeId = asString(record.node_id);
    if (!nodeId || seen.has(nodeId)) continue;
    seen.add(nodeId);
    const turn = typeof record.turn === "number" ? record.turn : undefined;
    const kind = asString(record.kind);
    result.push({
      nodeId,
      ...(turn !== undefined ? { turn } : {}),
      ...(kind ? { kind } : {}),
    });
  }
  return result;
}

function sanitizeIdPart(value: string): string {
  const cleaned = value
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return cleaned || "x";
}

function defaultTargetFields(
  conflict: GraphEditConflict,
  preferredTarget?: string,
  optionGroups?: GraphEditReply["option_groups"],
): Pick<ManualAnswer, "targetMode" | "targetNodeId" | "newEndingId" | "newEndingTitle" | "newEndingDescription" | "newEndingBranchId"> {
  const targets = allowedManualTargets(conflict, optionGroups);
  if (targets.length === 0) {
    return {
      targetMode: "new_ending",
      targetNodeId: "",
      newEndingId: "",
      newEndingTitle: "",
      newEndingDescription: "",
      newEndingBranchId: "",
    };
  }
  const chosen = preferredTarget && targets.some((item) => item.nodeId === preferredTarget)
    ? preferredTarget
    : targets[0].nodeId;
  return {
    targetMode: "existing",
    targetNodeId: chosen,
    newEndingId: "",
    newEndingTitle: "",
    newEndingDescription: "",
    newEndingBranchId: "",
  };
}

export function defaultManualAnswer(
  conflict: GraphEditConflict,
  optionGroups?: GraphEditReply["option_groups"],
): ManualAnswer {
  const kind = manualConflictKind(conflict);
  const entity = asRecord(conflict.entity);
  if (kind === "unsupported") return {};
  if (kind === "add_transition") {
    const approach = asString(entity.approach_id) ?? "approach";
    const outcome = asString(entity.outcome) ?? allowedManualOutcomes(conflict)[0] ?? "success";
    return {
      transitionId: `t_${sanitizeIdPart(approach)}_${sanitizeIdPart(outcome)}`,
      ...defaultTargetFields(conflict, undefined, optionGroups),
    };
  }
  if (kind === "rebind_transition") {
    const actions = allowedManualActions(conflict, optionGroups);
    const outcomes = allowedManualOutcomes(conflict);
    const entityOutcome = asString(entity.outcome);
    const approachId = actions[0]?.approachId ?? "";
    const selectedAction = actions.find((item) => item.approachId === approachId);
    const outcome =
      (entityOutcome && outcomes.includes(entityOutcome) ? entityOutcome : undefined) ??
      outcomes.find((item) => selectedAction?.outcomes.includes(item)) ??
      outcomes[0] ??
      "";
    return {
      mode: "rebind",
      approachId,
      outcome,
      ...defaultTargetFields(conflict, asString(entity.to_node_id), optionGroups),
    };
  }
  if (kind === "rebind_clue_source") {
    const actions = allowedManualActions(conflict, optionGroups);
    const outcomes = allowedManualOutcomes(conflict);
    const approachId = actions[0]?.approachId ?? "";
    const selectedAction = actions.find((item) => item.approachId === approachId);
    const outcome =
      outcomes.find((item) => selectedAction?.outcomes.includes(item)) ??
      outcomes[0] ??
      "";
    return { approachId, outcome, allowAddEffect: false };
  }
  const actions = allowedManualActions(conflict, optionGroups);
  const approachId = actions[0]?.approachId ?? "";
  return { approachId };
}

export function defaultManualAnswers(
  conflicts: GraphEditConflict[],
  optionGroups?: GraphEditReply["option_groups"],
): ManualAnswers {
  const result: ManualAnswers = {};
  for (const conflict of conflicts) {
    if (manualConflictKind(conflict) === "unsupported") continue;
    result[conflict.key] = defaultManualAnswer(conflict, optionGroups);
  }
  return result;
}

function unsupportedConflictMessage(conflict: GraphEditConflict): string {
  return `Конфликт «${conflict.code}» нельзя согласовать вручную в этом режиме. Откройте «Документ целиком».`;
}

function validateEntityId(value: string, label: string): string | undefined {
  if (!value) return `${label[0].toUpperCase()}${label.slice(1)} не заполнен.`;
  if (value.length > MAX_ID_LENGTH) return `${label[0].toUpperCase()}${label.slice(1)} слишком длинный.`;
  if (!ID_PATTERN.test(value)) {
    return `${label[0].toUpperCase()}${label.slice(1)} должен начинаться со строчной латинской буквы и содержать только a-z, 0-9, _ и -.`;
  }
  return undefined;
}

function buildTarget(
  conflict: GraphEditConflict,
  answer: ManualAnswer,
  optionGroups?: GraphEditReply["option_groups"],
): ExistingOrNewEndingTarget | string {
  const targets = allowedManualTargets(conflict, optionGroups);
  const mode = answer.targetMode ?? (targets.length ? "existing" : "new_ending");
  if (mode === "existing") {
    const nodeId = (answer.targetNodeId ?? "").trim();
    if (!nodeId) return "Выберите существующую цель перехода.";
    if (!targets.some((item) => item.nodeId === nodeId)) {
      return "Выбранная цель отсутствует в допустимых целях перехода.";
    }
    return { kind: "existing", node_id: nodeId };
  }
  if (mode !== "new_ending") return "Выберите цель перехода.";
  const nodeId = (answer.newEndingId ?? "").trim();
  const idError = validateEntityId(nodeId, "идентификатор нового финала");
  if (idError) return idError;
  const title = (answer.newEndingTitle ?? "").trim();
  if (!title) return "Укажите название нового финала.";
  const description = (answer.newEndingDescription ?? "").trim();
  if (!description) return "Укажите описание нового финала.";
  const branchId = (answer.newEndingBranchId ?? "").trim();
  if (branchId) {
    const branchError = validateEntityId(branchId, "идентификатор ветки нового финала");
    if (branchError) return branchError;
  }
  return {
    kind: "new_ending",
    node_id: nodeId,
    title,
    description,
    branch_id: branchId || null,
  };
}

type ExistingOrNewEndingTarget =
  | { kind: "existing"; node_id: string }
  | { kind: "new_ending"; node_id: string; title: string; description: string; branch_id: string | null };

function buildExpectedTransition(
  conflict: GraphEditConflict,
  dependencies: GraphEditDependency[],
): ExpectedTransition | string {
  const entity = asRecord(conflict.entity);
  const transitionId = asString(entity.transition_id);
  if (!transitionId) return "В конфликте не указан переход.";
  const dependency = dependencies.find((item) => {
    if (item.kind !== "outgoing_transition") return false;
    return asString(asRecord(item.details).transition_id) === transitionId;
  });
  if (!dependency) return `Не найден исходный переход «${transitionId}» в зависимостях анализа.`;
  const details = asRecord(dependency.details);
  const fromNodeId = asString(details.from_node_id);
  const toNodeId = asString(details.to_node_id);
  if (!fromNodeId || !toNodeId) {
    return `В зависимостях перехода «${transitionId}» не хватает исходного или целевого узла.`;
  }
  const triggerRaw = asRecord(details.trigger);
  let trigger: ExpectedTransition["trigger"];
  if (triggerRaw.kind === "ready") {
    trigger = { kind: "ready" };
  } else if (triggerRaw.kind === "approach") {
    const approachId = asString(triggerRaw.approach_id);
    const outcome = asString(triggerRaw.outcome);
    if (!approachId || (outcome !== "success" && outcome !== "failure")) {
      return `Триггер перехода «${transitionId}» неполный и не может быть использован в ручном решении.`;
    }
    trigger = { kind: "approach", approach_id: approachId, outcome } satisfies ApproachTrigger;
  } else {
    return `Триггер перехода «${transitionId}» нельзя использовать в ручном решении; откройте «Документ целиком».`;
  }
  return { from_node_id: fromNodeId, to_node_id: toNodeId, trigger };
}

function allowedApproachIds(
  conflict: GraphEditConflict,
  optionGroups?: GraphEditReply["option_groups"],
): string[] {
  return allowedManualActions(conflict, optionGroups).map((item) => item.approachId);
}

function validateApproach(
  conflict: GraphEditConflict,
  answer: ManualAnswer,
  label: string,
  optionGroups?: GraphEditReply["option_groups"],
): string | { approachId: string } {
  const approachId = (answer.approachId ?? "").trim();
  if (!approachId) return `Выберите способ для ${label}.`;
  if (!allowedApproachIds(conflict, optionGroups).includes(approachId)) {
    return `Выбранный способ отсутствует в допустимых действиях: ${label}.`;
  }
  return { approachId };
}

function validateOutcome(
  conflict: GraphEditConflict,
  answer: ManualAnswer,
  label: string,
  optionGroups?: GraphEditReply["option_groups"],
  approachId?: string,
): string | { outcome: "success" | "failure" } {
  const outcome = (answer.outcome ?? "").trim();
  if (!outcome) return `Выберите исход для ${label}.`;
  if (outcome !== "success" && outcome !== "failure") {
    return "Недопустимый исход: ожидается success или failure.";
  }
  if (!allowedManualOutcomes(conflict).includes(outcome)) {
    return `Выбранный исход недоступен для ${label}.`;
  }
  if (approachId) {
    const selectedAction = allowedManualActions(conflict, optionGroups).find(
      (item) => item.approachId === approachId,
    );
    if (selectedAction && selectedAction.outcomes.length > 0 && !selectedAction.outcomes.includes(outcome)) {
      return `Выбранный исход «${outcome}» недоступен для способа «${approachId}» (${label}).`;
    }
  }
  return { outcome };
}

function buildExpectedReference(conflict: GraphEditConflict): ActionReference | string {
  const entity = asRecord(conflict.entity);
  const nodeId = asString(entity.node_id);
  const approachId = asString(entity.approach_id);
  if (!nodeId || !approachId) {
    return "В конфликте не хватает сцены или старого способа.";
  }
  return { node_id: nodeId, approach_id: approachId };
}

export function buildManualDecision(
  conflict: GraphEditConflict,
  answer: ManualAnswer | undefined,
  dependencies: GraphEditDependency[],
  optionGroups?: GraphEditReply["option_groups"],
  snapshot?: string,
  rawText?: string,
): ManualDecision | string {
  const kind = manualConflictKind(conflict);
  if (kind === "unsupported") return unsupportedConflictMessage(conflict);
  const merged: ManualAnswer = { ...defaultManualAnswer(conflict, optionGroups), ...(answer ?? {}) };
  const entity = asRecord(conflict.entity);

  if (kind === "add_transition") {
    if (!asString(entity.approach_id) || !asString(entity.outcome)) {
      return "В конфликте отсутствуют способ или исход для нового перехода.";
    }
    const transitionId = (merged.transitionId ?? "").trim();
    const idError = validateEntityId(transitionId, "идентификатор перехода");
    if (idError) return idError;
    const target = buildTarget(conflict, merged, optionGroups);
    if (typeof target === "string") return target;
    return {
      kind: "add_transition",
      conflict_key: conflict.key,
      transition_id: transitionId,
      target,
    };
  }

  if (kind === "rebind_transition") {
    const expected = buildExpectedTransition(conflict, dependencies);
    if (typeof expected === "string") return expected;
    const mode = merged.mode ?? "rebind";
    if (mode === "remove") {
      return { kind: "remove_transition", conflict_key: conflict.key, expected };
    }
    if (mode !== "rebind") return "Неизвестный режим изменения перехода.";
    const approach = validateApproach(conflict, merged, "перехода", optionGroups);
    if (typeof approach === "string") return approach;
    const outcome = validateOutcome(conflict, merged, "перехода", optionGroups, approach.approachId);
    if (typeof outcome === "string") return outcome;
    const target = buildTarget(conflict, merged, optionGroups);
    if (typeof target === "string") return target;
    return {
      kind: "rebind_transition",
      conflict_key: conflict.key,
      expected,
      approach_id: approach.approachId,
      outcome: outcome.outcome,
      target,
    };
  }

  if (kind === "rebind_clue_source") {
    const expected = buildExpectedReference(conflict);
    if (typeof expected === "string") return expected;
    const approach = validateApproach(conflict, merged, "источника улики", optionGroups);
    if (typeof approach === "string") return approach;
    const outcome = validateOutcome(conflict, merged, "источника улики", optionGroups, approach.approachId);
    if (typeof outcome === "string") return outcome;
    // Согласие на добавление эффекта действует только для той пары
    // «способ + исход», снимка и текста, при которых оно было выдано.
    const textMatches =
      merged.allowAddEffectText === undefined ||
      (rawText !== undefined && merged.allowAddEffectText === rawText);
    const effectConsent =
      merged.allowAddEffect === true &&
      merged.allowAddEffectApproachId === approach.approachId &&
      merged.allowAddEffectOutcome === outcome.outcome &&
      merged.allowAddEffectSnapshot !== undefined &&
      merged.allowAddEffectSnapshot === snapshot &&
      textMatches;
    return {
      kind: "rebind_clue_source",
      conflict_key: conflict.key,
      expected,
      approach_id: approach.approachId,
      outcome: outcome.outcome,
      allow_add_effect: effectConsent,
    };
  }

  const expected = buildExpectedReference(conflict);
  if (typeof expected === "string") return "В конфликте шага маршрута не хватает сцены или старого способа.";
  const approach = validateApproach(conflict, merged, "шага маршрута", optionGroups);
  if (typeof approach === "string") return approach;
  return {
    kind: "rebind_route_step",
    conflict_key: conflict.key,
    expected,
    approach_id: approach.approachId,
  };
}

function exitKey(nodeId: string, approachId: string, outcome: string): string {
  return `${nodeId}\u0000${approachId}\u0000${outcome}`;
}

function missingConflictExit(
  conflict: GraphEditConflict,
): { nodeId: string; approachId: string; outcome: string } | null {
  if (conflict.code !== "missing_transition") return null;
  const entity = asRecord(conflict.entity);
  const nodeId = asString(entity.node_id);
  const approachId = asString(entity.approach_id);
  const outcome = asString(entity.outcome);
  return nodeId && approachId && outcome ? { nodeId, approachId, outcome } : null;
}

export function evaluateManualDecisions(
  conflicts: GraphEditConflict[],
  answers: ManualAnswers,
  dependencies: GraphEditDependency[],
  optionGroups?: GraphEditReply["option_groups"],
  snapshot?: string,
  rawText?: string,
): ManualDecisionsResult {
  const built: Array<{ conflict: GraphEditConflict; result: ManualDecision | string }> = [];
  for (const conflict of conflicts) {
    const kind = manualConflictKind(conflict);
    if (kind === "unsupported") {
      built.push({ conflict, result: unsupportedConflictMessage(conflict) });
      continue;
    }
    const answer = answers[conflict.key];
    if (!answer) {
      built.push({ conflict, result: `Для конфликта «${conflict.key}» не выбрано решение.` });
      continue;
    }
    built.push({
      conflict,
      result: buildManualDecision(conflict, answer, dependencies, optionGroups, snapshot, rawText),
    });
  }
  // Сервер считает перепривязку переходом решением и для отсутствующего
  // выхода, который она закрывает. Отдельное добавление для того же выхода
  // заняло бы тот же переход и сорвало бы проверку. Несколько перепривязок
  // в один выход тоже невозможны — блокируем закрыто с причиной.
  const rebindsByExit = new Map<string, Array<{ conflict: GraphEditConflict; decision: RebindTransitionDecision }>>();
  for (const { conflict, result } of built) {
    if (typeof result !== "string" && result.kind === "rebind_transition") {
      const slot = exitKey(result.expected.from_node_id, result.approach_id, result.outcome);
      const list = rebindsByExit.get(slot) ?? [];
      list.push({ conflict, decision: result });
      rebindsByExit.set(slot, list);
    }
  }
  const claimedExits = new Set<string>();
  const duplicateRebindMessages = new Map<string, string>();
  for (const [slot, entries] of rebindsByExit) {
    if (entries.length === 1) {
      claimedExits.add(slot);
    } else {
      for (const { conflict, decision } of entries) {
        duplicateRebindMessages.set(
          conflict.key,
          `Нельзя переназначить несколько переходов на один выход (способ «${decision.approach_id}», исход «${decision.outcome}»).`,
        );
      }
    }
  }
  const decisions: ManualDecision[] = [];
  const issues: ManualDecisionIssue[] = [];
  for (const { conflict, result } of built) {
    const duplicateMsg = duplicateRebindMessages.get(conflict.key);
    if (duplicateMsg) {
      issues.push({ conflictKey: conflict.key, message: duplicateMsg });
      continue;
    }
    const missingExit = missingConflictExit(conflict);
    if (
      missingExit &&
      claimedExits.has(exitKey(missingExit.nodeId, missingExit.approachId, missingExit.outcome))
    ) {
      continue;
    }
    if (typeof result === "string") {
      issues.push({ conflictKey: conflict.key, message: result });
    } else {
      decisions.push(result);
    }
  }
  return { decisions, issues };
}

/** Отсутствующие выходы, которые закроет согласованная перепривязка: ключ конфликта → ID перехода. */
export function coveredMissingTransitions(
  conflicts: GraphEditConflict[],
  answers: ManualAnswers,
  dependencies: GraphEditDependency[],
  optionGroups?: GraphEditReply["option_groups"],
  snapshot?: string,
  rawText?: string,
): Record<string, string> {
  const { decisions } = evaluateManualDecisions(conflicts, answers, dependencies, optionGroups, snapshot, rawText);
  const byKey = new Map(conflicts.map((conflict) => [conflict.key, conflict]));
  const claimed = new Map<string, string>();
  for (const decision of decisions) {
    if (decision.kind !== "rebind_transition") continue;
    const source = byKey.get(decision.conflict_key);
    const transitionId = asString(asRecord(source?.entity).transition_id);
    if (transitionId) {
      claimed.set(exitKey(decision.expected.from_node_id, decision.approach_id, decision.outcome), transitionId);
    }
  }
  const covered: Record<string, string> = {};
  for (const conflict of conflicts) {
    const missingExit = missingConflictExit(conflict);
    if (!missingExit) continue;
    const transitionId = claimed.get(exitKey(missingExit.nodeId, missingExit.approachId, missingExit.outcome));
    if (transitionId) covered[conflict.key] = transitionId;
  }
  return covered;
}
