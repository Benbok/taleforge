import { useMemo, useRef, useState } from "react";

import type { SchemaIssue } from "../../lib/jsonCheck";
import { assistantSourceKey, type AssistantSourceRef } from "./assistantSource";
import GraphConflictPanel from "./GraphConflictPanel";
import GraphEditProposal from "./GraphEditProposal";
import { useGraphEditAnalysis } from "./useGraphEditAnalysis";
import {
  defaultManualAnswers,
  evaluateManualDecisions,
  manualConflictKind,
  type ManualAnswers,
  type NodeGraphEditAnswers,
} from "./graphEditDecisions";
import type { GraphEditReply } from "../../lib/api.gen";
import {
  validateAdventureStructure,
  type AdventureDocumentV2,
  type StoryNodeV2,
} from "./adventureDocument";
import {
  formatDocumentJson,
  formatNodeJson,
  parseDocumentJson,
  parseEditorJson,
  parseJsonObject,
  parseNodeJson,
  replaceNode,
  type AdventureJsonDrafts,
  type JsonEditScope,
  type JsonTextDraft,
} from "./adventureJsonEdit";

const MANUAL_STATUS_LABELS: Record<GraphEditReply["status"], string> = {
  analyzed: "Связи проверены",
  needs_clarification: "Нужны уточнения",
  scope_conflict: "Конфликт области",
  validation_failed: "Ошибки проверки",
  no_changes: "Изменений нет",
  ready: "Готово к применению",
  stale: "Ответ устарел",
};

/**
 * Черновик поверх изменившегося исходного JSON — устаревшее состояние (T).
 * Пока автор не перенёс T в актуальный JSON, анализ и ручное применение
 * запрещены: опубликованное предложение относится к другому тексту.
 */
const STALE_DRAFT_MESSAGE =
  "Исходный JSON изменился после начала правки. Скопируйте черновик, затем сбросьте поле и перенесите правки в актуальный JSON.";

const STALE_MANUAL_MESSAGE =
  "Текст или документ изменились после запроса — проверьте связи заново.";

/** Путь узла в документе: по нему отличаем правки самого узла от связанных. */
function nodePath(document: AdventureDocumentV2, nodeId: string): string {
  const turnIndex = document.adventure.turns.findIndex((turn) =>
    turn.nodes.some((node) => node.id === nodeId),
  );
  if (turnIndex < 0) return "";
  const nodeIndex = document.adventure.turns[turnIndex].nodes.findIndex((node) => node.id === nodeId);
  return `adventure.turns[${turnIndex}].nodes[${nodeIndex}]`;
}

/**
 * Правка приключения как JSON. Узел меняется по одному; взаимозависимые правки
 * (новый подход вместе с переходом, новая концовка) вносятся режимом всего документа
 * и применяются одной операцией, иначе валидатор справедливо не пропустит половину.
 */
export default function AdventureJsonEditor({
  document,
  node,
  source,
  scope,
  drafts,
  onScopeChange,
  onDraftsChange,
  nodeGraphAnswers,
  onNodeGraphAnswersChange,
  onClearNodesGraphAnswers,
  onAskAssistant,
  onChange,
}: {
  document: AdventureDocumentV2;
  node: StoryNodeV2;
  source: AssistantSourceRef;
  scope: JsonEditScope;
  drafts: AdventureJsonDrafts;
  onScopeChange: (scope: JsonEditScope) => void;
  onDraftsChange: (drafts: AdventureJsonDrafts) => void;
  nodeGraphAnswers?: NodeGraphEditAnswers;
  onNodeGraphAnswersChange?: (next: NodeGraphEditAnswers | undefined) => void;
  onClearNodesGraphAnswers?: (nodeIds: string[]) => void;
  onAskAssistant?: (prompt: string) => void;
  onChange: (next: AdventureDocumentV2) => void;
}) {
  const editorRef = useRef<HTMLTextAreaElement>(null);
  const nodeSource = useMemo(() => formatNodeJson(node), [node]);
  const documentSource = useMemo(() => scope === "document" ? formatDocumentJson(document) : "", [scope, document]);
  const current = scope === "node" ? nodeSource : documentSource;
  const nodeDraft = drafts.nodes.find(({ id }) => id === node.id);
  const draft = scope === "node" ? nodeDraft : drafts.document;
  const text = draft?.text ?? current;
  const [issues, setIssues] = useState<SchemaIssue[]>([]);
  const [copyStatus, setCopyStatus] = useState<string | null>(null);
  const [localNodeAnswers, setLocalNodeAnswers] = useState<NodeGraphEditAnswers | undefined>(undefined);
  const activeNodeAnswers = onNodeGraphAnswersChange ? nodeGraphAnswers : localNodeAnswers;
  const setActiveNodeAnswers = onNodeGraphAnswersChange ?? setLocalNodeAnswers;
  const stale = Boolean(draft && draft.base !== current && text !== current);
  const dirty = Boolean(draft);
  const graphCheck = useGraphEditAnalysis({
    editorText: text,
    document,
    source,
    nodeId: node.id,
    scope,
  });
  const analysisReply = graphCheck.state.status === "result" ? graphCheck.state.reply : null;
  const boundAnswers =
    scope === "node" && activeNodeAnswers && activeNodeAnswers.text === text
      ? activeNodeAnswers.answers
      : undefined;
  const effectiveAnswers = useMemo(() => {
    const defaults = defaultManualAnswers(analysisReply?.conflicts ?? [], analysisReply?.option_groups);
    if (!boundAnswers || !analysisReply) return defaults;
    const merged: ManualAnswers = { ...defaults };
    for (const conflict of analysisReply.conflicts ?? []) {
      if (manualConflictKind(conflict) === "unsupported") continue;
      if (Object.prototype.hasOwnProperty.call(boundAnswers, conflict.key)) {
        merged[conflict.key] = { ...defaults[conflict.key], ...boundAnswers[conflict.key] };
      }
    }
    return merged;
  }, [analysisReply, boundAnswers]);
  const manualState = graphCheck.manualState;
  const manualResult = manualState.status === "result" ? manualState : null;
  const manualReady =
    manualResult && manualResult.reply.status === "ready" ? manualResult : null;
  const turnNumber =
    document.adventure.turns.find((turn) => turn.nodes.some((item) => item.id === node.id))?.number ?? null;
  const prefix = nodePath(document, node.id);
  const touchesOthers =
    scope === "node" &&
    issues.some(
      (issue) =>
        prefix === "" ||
        !issue.path.startsWith(prefix) ||
        /переход|маршрут|улик|финал/i.test(issue.message),
    );

  function updateDraft(next?: JsonTextDraft) {
    if (scope === "document") {
      onDraftsChange({ ...drafts, document: next });
    } else {
      const nodes = drafts.nodes.filter(({ id }) => id !== node.id);
      if (next) nodes.push({ id: node.id, ...next });
      onDraftsChange({ ...drafts, nodes });
      if (!next) setActiveNodeAnswers(undefined);
    }
  }

  function changeText(value: string) {
    if (scope === "node" && activeNodeAnswers && activeNodeAnswers.text !== value) {
      setActiveNodeAnswers(undefined);
    }
    setCopyStatus(null);
    updateDraft(value === current ? undefined : { base: draft?.base ?? current, text: value });
    setIssues([]);
  }

  function switchScope(next: JsonEditScope) {
    if (next === scope) return;
    if (next === "document" && nodeDraft && !drafts.document && !stale) {
      const { value } = parseJsonObject(nodeDraft.text);
      if (value?.id === node.id && value.kind === node.kind) {
        const base = formatDocumentJson(document);
        const nextText = formatDocumentJson(replaceNode(document, node.id, value as StoryNodeV2));
        if (nextText !== base) onDraftsChange({ ...drafts, document: { base, text: nextText } });
      }
    }
    onScopeChange(next);
    setIssues([]);
  }

  /** Применяет текст редактора в выбранном режиме. Возвращает ошибки проверки; пусто — применено. */
  function applyText(raw: string, targetScope: JsonEditScope): SchemaIssue[] {
    if (targetScope === "node") {
      const result = parseNodeJson(raw, node, document);
      if (!result.node) {
        return result.issues;
      }
      setIssues([]);
      updateDraft();
      onChange(replaceNode(document, node.id, result.node));
      return [];
    }
    const result = parseDocumentJson(raw, document);
    if (!result.document) {
      return result.issues;
    }
    setIssues([]);
    // Clear only node drafts whose contents actually made it into the applied document.
    const appliedNodes = new Map(result.document.adventure.turns.flatMap((turn) =>
      turn.nodes.map((item) => [item.id, formatNodeJson(item)] as const),
    ));
    const remainingNodes = drafts.nodes.filter(({ id, text: raw }) => {
      const { value } = parseJsonObject(raw);
      return !value || JSON.stringify(value, null, 2) !== appliedNodes.get(id);
    });
    const remainingIds = new Set(remainingNodes.map((item) => item.id));
    const clearedIds = drafts.nodes
      .filter((item) => !remainingIds.has(item.id))
      .map((item) => item.id);
    if (clearedIds.length > 0) onClearNodesGraphAnswers?.(clearedIds);
    onDraftsChange({ nodes: remainingNodes });
    onChange(result.document);
    return [];
  }

  function apply() {
    if (!draft || stale || text === current) return;
    setIssues(applyText(text, scope));
  }

  function format() {
    // Форматирование не проверяет смысл: оно не должно блокировать правку недоделанного JSON.
    const parsed = parseEditorJson(text);
    if (parsed.issues.length) {
      setIssues(parsed.issues);
      return;
    }
    changeText(JSON.stringify(parsed.value, null, 2));
  }

  function changeManualAnswers(next: ManualAnswers) {
    if (!analysisReply || stale) return;
    setActiveNodeAnswers({ text, answers: next });
    setIssues([]);
    graphCheck.invalidateManual();
  }

  function runGraphCheck() {
    if (stale) return;
    void graphCheck.check();
  }

  async function checkManual() {
    if (!analysisReply || stale) return;
    const evaluated = evaluateManualDecisions(
      analysisReply.conflicts ?? [],
      effectiveAnswers,
      analysisReply.dependencies ?? [],
      analysisReply.option_groups,
      analysisReply.snapshot,
      text,
    );
    if (evaluated.issues.length > 0) return;
    setIssues([]);
    await graphCheck.checkManual(evaluated.decisions, analysisReply.snapshot);
  }

  function applyManualCandidate(): boolean {
    const manual = graphCheck.manualState;
    if (manual.status !== "result" || manual.reply.status !== "ready") return false;
    if (stale) {
      setIssues([{ path: "(черновик)", message: STALE_DRAFT_MESSAGE }]);
      return false;
    }
    const binding = manual.binding;
    if (
      binding.editorText !== text ||
      binding.document !== document ||
      binding.sourceKey !== assistantSourceKey(source) ||
      binding.nodeId !== node.id ||
      binding.scope !== scope
    ) {
      setIssues([{
        path: "(устаревшее предложение)",
        message: STALE_MANUAL_MESSAGE,
      }]);
      return false;
    }
    if (drafts.document) return false;
    const rawCandidate = manual.reply.candidate_document;
    if (!rawCandidate) {
      setIssues([{ path: "(документ)", message: "Сервер не вернул проверенный документ для применения." }]);
      return false;
    }
    let candidate: AdventureDocumentV2 | null = null;
    let problems: SchemaIssue[] = [];
    try {
      const serialized = JSON.stringify(rawCandidate, null, 2);
      if (typeof serialized !== "string") {
        problems = [{ path: "(корень)", message: "Нужен JSON-объект." }];
      } else {
        const parsed = parseJsonObject(serialized);
        if (!parsed.value) {
          problems = parsed.issues;
        } else if (parsed.value.schema_version !== document.schema_version) {
          problems = [{
            path: "schema_version",
            message: `Поле schema_version менять нельзя: ожидается ${document.schema_version}.`,
          }];
        } else {
          const structural = validateAdventureStructure(parsed.value);
          if (structural.length > 0) {
            problems = structural;
          } else {
            candidate = parsed.value as unknown as AdventureDocumentV2;
          }
        }
      }
    } catch {
      problems = [{ path: "(корень)", message: "Не удалось проверить предложенный документ." }];
    }
    if (!candidate) {
      setIssues(
        problems.length > 0
          ? problems
          : [{ path: "(корень)", message: "Предложенный документ не прошёл проверку." }],
      );
      return false;
    }
    // Панель с применением исчезнет; фокус переводим в редактор заранее.
    editorRef.current?.focus();
    setActiveNodeAnswers(undefined);
    onDraftsChange({ ...drafts, nodes: drafts.nodes.filter(({ id }) => id !== node.id) });
    setIssues([]);
    onChange(candidate);
    return true;
  }

  async function copyEditorText() {
    try {
      const clipboard = globalThis.navigator?.clipboard;
      if (clipboard && typeof clipboard.writeText === "function") {
        await clipboard.writeText(text);
        setCopyStatus("Текст скопирован");
        return;
      }
    } catch {
      // Fallback below
    }
    try {
      const doc = window.document;
      if (doc?.body && typeof doc.execCommand === "function") {
        const helper = doc.createElement("textarea");
        helper.value = text;
        helper.setAttribute("readonly", "");
        helper.style.position = "fixed";
        helper.style.opacity = "0";
        doc.body.appendChild(helper);
        helper.select();
        const copied = doc.execCommand("copy");
        doc.body.removeChild(helper);
        if (copied) {
          setCopyStatus("Текст скопирован");
          return;
        }
      }
    } catch {
      // ignore fallback failure
    }
    setCopyStatus("Не удалось скопировать автоматически — выделите и скопируйте текст вручную.");
  }

  function cancelManual() {
    editorRef.current?.focus();
    graphCheck.clearManual();
  }

  /** Единственная правка из анализа связей: заменить верхнеуровневое id в черновике. */
  function applySelectedNodeId(
    nextText: string,
    expectedText: string,
  ): { ok: boolean; message?: string } {
    if (stale) {
      return { ok: false, message: STALE_DRAFT_MESSAGE };
    }
    if (text !== expectedText) {
      return { ok: false, message: "Текст уже изменился — проверьте связи заново." };
    }
    // Панель с данным действием исчезнет; заранее переводим фокус в редактор.
    editorRef.current?.focus();
    changeText(nextText);
    return { ok: true };
  }

  return (
    <div className="min-w-0 space-y-2 text-sm tf-tab-content">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Что править">
        {(
          [
            ["node", "Узел"],
            ["document", "Документ целиком"],
          ] as Array<[JsonEditScope, string]>
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            aria-pressed={scope === id}
            onClick={() => switchScope(id)}
            className={`btn px-3 py-1.5 text-xs ${scope === id ? "border-accent bg-accent/15 text-ink" : "bg-raised text-ink-2"}`}
          >
            {label}
          </button>
        ))}
      </div>
      <p className="text-xs text-muted">
        {scope === "node"
          ? "Только выбранный узел. Место узла в ходе и переходы не меняются; тип и идентификатор менять нельзя."
          : "Весь документ: узлы, переходы, маршруты и улики проверяются вместе. Здесь вносятся взаимозависимые правки, которые по одному куску валидатор не пропустит."}
      </p>
      <label className="grid gap-1 text-xs text-muted">
        {scope === "node" ? "JSON узла" : "JSON документа"}
        <textarea
          ref={editorRef}
          aria-label={scope === "node" ? "JSON узла" : "JSON документа"}
          value={text}
          spellCheck={false}
          rows={22}
          onChange={(e) => changeText(e.target.value)}
          className="field min-h-96 w-full min-w-0 px-2.5 py-1.5 font-mono text-xs leading-relaxed"
        />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={apply} disabled={!dirty || stale} className="btn px-3 py-1.5 text-xs">
          Применить JSON
        </button>
        <button type="button" onClick={format} className="btn px-3 py-1.5 text-xs">
          Форматировать JSON
        </button>
        <button type="button" onClick={() => void copyEditorText()} className="btn px-3 py-1.5 text-xs">
          Скопировать текст
        </button>
        <button
          type="button"
          onClick={() => {
            updateDraft();
            setIssues([]);
            setCopyStatus(null);
          }}
          disabled={!dirty}
          className="btn px-3 py-1.5 text-xs"
        >
          {scope === "node" ? "Сбросить к узлу" : "Сбросить к документу"}
        </button>
        {scope === "node" && node.kind === "scene" && (
          <button
            type="button"
            onClick={runGraphCheck}
            disabled={stale}
            title={stale ? STALE_DRAFT_MESSAGE : undefined}
            className="btn px-3 py-1.5 text-xs"
          >
            Проверить связи
          </button>
        )}
        {dirty && <span className="text-xs text-muted">Есть неприменённые изменения</span>}
        {copyStatus && <span role="status" className="text-xs text-muted">{copyStatus}</span>}
      </div>
      {stale && (
        <p role="status" className="text-xs text-bad">
          {STALE_DRAFT_MESSAGE}
        </p>
      )}
      {issues.length > 0 && (
        <div role="alert" className="rounded border border-bad/40 bg-bad/10 px-2.5 py-2 text-xs text-bad">
          <p className="font-medium">Замена не применена:</p>
          <ul className="mt-1 space-y-0.5">
            {issues.slice(0, 12).map((issue) => (
              <li key={`${issue.path}:${issue.message}`}>
                <code className="break-all">{issue.path}</code> — {issue.message}
              </li>
            ))}
          </ul>
          {touchesOthers && (
            <div className="mt-2 space-y-1.5">
              <p>
                Правка опирается на другие части документа: переходы, маршруты или улики.
                {drafts.document
                  ? " Уже есть отдельный черновик документа. Перенесите правку узла в него вручную."
                  : " Откройте «Документ целиком», чтобы перенести правку узла в документ."}
              </p>
              <button
                type="button"
                onClick={() => switchScope("document")}
                className="btn px-2.5 py-1 text-xs"
              >
                Открыть «Документ целиком»
              </button>
            </div>
          )}
          {onAskAssistant && (
            <div className="mt-2">
              <button
                type="button"
                onClick={() => onAskAssistant("Проверь текущий JSON и исправь ошибки проверки.")}
                className="btn px-2.5 py-1 text-xs"
              >
                Спросить ИИ, как исправить
              </button>
            </div>
          )}
        </div>
      )}
      {scope === "node" && node.kind === "scene" && graphCheck.state.status === "loading" && (
        <p role="status" className="text-xs text-muted">
          Проверяем связи…
        </p>
      )}
      {graphCheck.state.status === "error" && (
        <p role="alert" className="rounded border border-bad/40 bg-bad/10 px-2.5 py-2 text-xs text-bad">
          {graphCheck.state.message}
        </p>
      )}
      {!stale && analysisReply && (
        <GraphConflictPanel
          nodeId={node.id}
          turn={turnNumber}
          rawText={text}
          nodeKind={node.kind}
          reply={analysisReply}
          onApplySelectedNodeId={applySelectedNodeId}
          answers={effectiveAnswers}
          onAnswersChange={changeManualAnswers}
          onCheckManual={() => void checkManual()}
          checking={manualState.status === "checking"}
        />
      )}
      {manualState.status === "error" && (
        <p role="alert" className="rounded border border-bad/40 bg-bad/10 px-2.5 py-2 text-xs text-bad">
          {manualState.message}
        </p>
      )}
      {!stale && manualResult && manualResult.reply.status !== "ready" && (
        <section
          aria-label="Проверка ручных решений"
          className="space-y-1 rounded-xl border border-line bg-raised p-3 text-xs"
        >
          <p className="font-medium text-ink">
            Ручные решения: {MANUAL_STATUS_LABELS[manualResult.reply.status] ?? manualResult.reply.status}
          </p>
          {manualResult.reply.questions?.map((question) => (
            <p key={`question:${question.key}`} className="text-ink-2">{question.message}</p>
          ))}
          {manualResult.reply.conflicts?.map((conflict) => (
            <p key={`conflict:${conflict.key}`} className="text-ink-2">{conflict.message}</p>
          ))}
          {manualResult.reply.issues?.map((issue) => (
            <p key={`issue:${issue.key}`} className="text-ink-2">
              {issue.path ? `${issue.path}: ` : ""}
              {issue.message}
            </p>
          ))}
        </section>
      )}
      {!stale && manualReady && manualReady.reply.preview && (
        <GraphEditProposal
          preview={manualReady.reply.preview}
          blockedReason={
            stale
              ? STALE_DRAFT_MESSAGE
              : drafts.document
                ? "Открыт черновик документа целиком. Примените или сбросьте его, чтобы применить правку графа."
                : !manualReady.reply.candidate_document
                  ? "Сервер не вернул проверенный документ для применения."
                  : undefined
          }
          decisions={manualReady.decisions}
          questions={manualReady.reply.questions}
          onApply={applyManualCandidate}
          onCancel={cancelManual}
        />
      )}
      {!stale && manualReady && !manualReady.reply.preview && (
        <p role="alert" className="rounded border border-bad/40 bg-bad/10 px-2.5 py-2 text-xs text-bad">
          Сервер не вернул предпросмотр проверенной правки.
        </p>
      )}
      {!stale && manualReady && manualReady.reply.preview && drafts.document && (
        <button
          type="button"
          onClick={() => switchScope("document")}
          className="btn px-3 py-1.5 text-xs"
        >
          Открыть «Документ целиком»
        </button>
      )}
    </div>
  );
}
