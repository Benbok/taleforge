import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { ApiError } from "../../lib/api";
import {
  authoring,
  newRequestKey,
  type AdventureProposalIssue,
  type AssistantHistoryEntry,
  type GraphEditDelta,
  type ProposalWorkspace,
} from "../../lib/authoring";
import { useSession } from "../../stores/session";
import type { AdventureDocumentV2, StoryNodeV2 } from "./adventureDocument";
import type { JsonEditScope } from "./adventureJsonEdit";
import {
  EMPTY_ASSISTANT_BUCKET,
  STALE_PROPOSAL_MESSAGE,
  adventureAssistantThreadKey,
  isProposalStale,
  resetAdventureAssistantStore,
  truncateHistoryContent,
  useAdventureAssistantStore,
  type AssistantContextSnapshot,
  type AssistantPanelMessage,
  type AssistantProposalState,
} from "./adventureAssistantStore";
import {
  assistantSourceKey,
  buildApiSource,
  expectedBaseRevision,
  type AssistantSourceRef,
} from "./assistantSource";

export {
  STALE_PROPOSAL_MESSAGE,
  adventureAssistantThreadKey,
  isProposalStale,
  resetAdventureAssistantStore,
  truncateHistoryContent,
  useAdventureAssistantStore,
  type AssistantContextSnapshot,
  type AssistantPanelMessage,
  type AssistantProposalState,
};

export type ApplyAssistantDocumentMeta = {
  snapshot: AssistantContextSnapshot;
  proposalScope: JsonEditScope;
  snapshotToken: string;
};

export type ApplyAssistantDocumentResult = { ok: boolean; message?: string };

const PROPOSAL_STATUS_LABELS: Record<AssistantProposalState["status"], string> = {
  pending: "Ждёт решения",
  applied: "Применено к документу",
  rejected: "Отклонено",
};

const DELTA_KIND_LABELS: Record<GraphEditDelta["kind"], string> = {
  added: "Добавлено",
  removed: "Удалено",
  changed: "Изменено",
};

function findNodeTitle(document: AdventureDocumentV2, nodeId: string): string | null {
  for (const turn of document.adventure.turns) {
    const found = turn.nodes.find((node) => node.id === nodeId);
    if (found) return found.title;
  }
  return null;
}

function formatPreviewValue(value: unknown): string {
  if (typeof value === "string") return value || "(пустая строка)";
  return JSON.stringify(value, null, 2) ?? "Нет значения";
}

function ProposalReview({ message, proposal, trigger, onClose }: {
  message: AssistantPanelMessage;
  proposal: AssistantProposalState;
  trigger: HTMLButtonElement;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();

  useLayoutEffect(() => {
    const dialog = dialogRef.current!;
    dialog.showModal();
    closeRef.current?.focus();
    return () => {
      if (dialog.open) dialog.close();
      if (trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  }, [trigger]);

  return (
    <dialog ref={dialogRef} aria-labelledby={titleId}
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      className="fixed inset-0 m-auto w-[calc(100%-1rem)] max-w-6xl overflow-hidden rounded-xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/60">
      <div className="flex max-h-[calc(100dvh-1rem)] flex-col sm:max-h-[88dvh]">
        <header className="flex shrink-0 flex-wrap items-start justify-between gap-2 border-b border-line px-4 py-3 sm:px-6">
          <div className="min-w-0">
            <h2 id={titleId} className="font-heading text-lg">Просмотр изменений</h2>
            <p className="break-words text-xs text-muted">{message.nodeTitle} · {PROPOSAL_STATUS_LABELS[proposal.status]}</p>
          </div>
          <button ref={closeRef} type="button" onClick={onClose} className="btn px-3 py-2 text-xs">Закрыть просмотр</button>
        </header>
        <div role="region" aria-label="Полный текст изменений" tabIndex={0}
          className="min-h-0 space-y-4 overflow-y-auto overscroll-contain p-4 sm:p-6">
          <p className="whitespace-pre-wrap [overflow-wrap:anywhere] text-sm leading-relaxed">{message.content}</p>
          <ol className="space-y-4">
            {proposal.preview.map((delta, index) => (
              <li key={`${delta.path}:${index}`} className="min-w-0 rounded-xl border border-line bg-raised p-3 sm:p-4">
                <h3 className="mb-3 text-sm font-semibold">
                  {index + 1}. {DELTA_KIND_LABELS[delta.kind]}:{" "}
                  <code className="[overflow-wrap:anywhere] text-xs font-normal text-muted">{delta.path}</code>
                </h3>
                <div className={`grid gap-3 ${delta.kind === "changed" ? "md:grid-cols-2" : ""}`}>
                  {delta.kind !== "added" && <ReviewValue label="Было" value={delta.before} />}
                  {delta.kind !== "removed" && <ReviewValue label="Стало" value={delta.after} />}
                </div>
              </li>
            ))}
          </ol>
          {proposal.preview.length === 0 && <p className="text-sm text-muted">Изменений в документе нет.</p>}
          <IssueList issues={proposal.remainingIssues} title="Оставшиеся ошибки документа:" tone="warn" />
        </div>
      </div>
    </dialog>
  );
}

function ReviewValue({ label, value }: { label: "Было" | "Стало"; value: unknown }) {
  return (
    <section className={`min-w-0 rounded-lg border bg-surface p-3 ${label === "Стало" ? "border-accent/50" : "border-line"}`}>
      <h4 className="mb-1 text-xs font-semibold text-muted">{label}</h4>
      <div className={`whitespace-pre-wrap [overflow-wrap:anywhere] leading-relaxed ${typeof value === "string" ? "text-sm" : "font-mono text-xs"}`}>
        {formatPreviewValue(value)}
      </div>
    </section>
  );
}

function extractApiErrorMessage(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return "Не удалось получить ответ помощника. Повторите запрос.";
  }
  const data = err.data as { detail?: unknown } | undefined;
  const detail = data?.detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (!item || typeof item !== "object") return "";
        const rec = item as { loc?: unknown; msg?: unknown };
        const msg = typeof rec.msg === "string" ? rec.msg : "";
        const loc = Array.isArray(rec.loc) ? rec.loc.join(".") : "";
        return loc && msg ? `${loc}: ${msg}` : msg;
      })
      .filter(Boolean);
    if (parts.length > 0) return parts.join("; ");
  }
  return err.message || `Ошибка сервера (${err.status}).`;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function IssueList({
  issues,
  title,
  tone,
}: {
  issues: AdventureProposalIssue[];
  title: string;
  tone: "error" | "warn";
}) {
  if (issues.length === 0) return null;
  const boxClass =
    tone === "error"
      ? "space-y-1 rounded-lg border border-bad/40 bg-ember-bg p-2 text-xs text-bad"
      : "space-y-1 rounded-lg border border-accent/40 bg-accent/10 p-2 text-xs text-ink";
  return (
    <div role={tone === "error" ? "alert" : undefined} className={boxClass}>
      <p className="font-medium">{title}</p>
      <ul className="space-y-0.5 text-ink">
        {issues.map((issue, idx) => (
          <li key={`${issue.code}:${issue.path ?? ""}:${idx}`} className="break-words">
            {issue.path ? <code className="break-all opacity-80">{issue.path}</code> : null}
            {issue.path ? " — " : ""}
            {issue.message}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Единый «Помощник ИИ» редактора приключений.
 * Монтируется на уровне всего редактора, хранит один поток на автора и документ,
 * видит активный JSON-черновик (если есть) и применяет готовые кандидаты документа.
 */
export default function AdventureAssistantPanel({
  document,
  selectedNode,
  source,
  historyDocId,
  workspace = null,
  request = null,
  openSignal = 0,
  parentObservesContext = false,
  className = "",
  onConsumeRequest,
  onApplyDocument,
  onSelectNode,
  onClose,
}: {
  document: AdventureDocumentV2;
  selectedNode: StoryNodeV2 | null;
  source: AssistantSourceRef;
  historyDocId: string;
  workspace?: ProposalWorkspace | null;
  request?: { id: number; text: string } | null;
  openSignal?: number;
  parentObservesContext?: boolean;
  className?: string;
  onConsumeRequest?: (id: number) => void;
  onApplyDocument: (
    candidate: Record<string, unknown>,
    meta: ApplyAssistantDocumentMeta,
  ) => ApplyAssistantDocumentResult;
  onSelectNode?: (nodeId: string) => void;
  onClose?: () => void;
}) {
  const authorId = useSession((s) => s.user?.id ?? "anon");
  const threadKey = adventureAssistantThreadKey(authorId, historyDocId);
  const bucket = useAdventureAssistantStore((s) => s.threads[threadKey] ?? EMPTY_ASSISTANT_BUCKET);
  const contextToken = useAdventureAssistantStore((s) => s.contextToken);
  const observeContext = useAdventureAssistantStore((s) => s.observeContext);
  const observeEditorText = useAdventureAssistantStore((s) => s.observeEditorText);

  const nodeId = selectedNode?.id ?? "";
  const workspaceScope = workspace?.scope ?? null;
  const editorText = workspace?.editor_text ?? null;

  const currentSnapshot: AssistantContextSnapshot = {
    document,
    source,
    nodeId,
    workspaceScope,
    editorText,
    threadKey,
    requestSeq: bucket.seq,
    contextToken,
  };

  const historyId = useId();
  const scrollRegionRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const isNearBottomRef = useRef(true);
  const [collapsedByThread, setCollapsedByThread] = useState<Record<string, boolean>>({});
  const collapsed = collapsedByThread[threadKey] ?? false;
  const prevThreadKeyRef = useRef<string | null>(null);
  const prevCollapsedRef = useRef(collapsed);
  const pendingScrollWhileCollapsedRef = useRef<Record<string, boolean>>({});
  const prevMessageCountRef = useRef(bucket.messages.length);
  const prevPendingRef = useRef(bucket.pending);

  const [input, setInput] = useState("");
  const [feedback, setFeedback] = useState<Record<string, string>>({});
  const [review, setReview] = useState<{ threadKey: string; id: string; trigger: HTMLButtonElement } | null>(null);
  const reviewMessage = review?.threadKey === threadKey && !collapsed
    ? bucket.messages.find((message) => message.id === review.id)
    : undefined;
  const lastRequestId = useRef(0);
  const lastOpenSignal = useRef(0);

  function handleScroll() {
    const el = scrollRegionRef.current;
    if (!el) return;
    isNearBottomRef.current =
      el.clientHeight === 0 || el.scrollHeight - el.scrollTop - el.clientHeight < 48;
  }

  useLayoutEffect(() => {
    if (!parentObservesContext) {
      observeContext({
        threadKey,
        document,
        nodeId,
        scope: workspaceScope ?? "node",
        sourceKey: assistantSourceKey(source),
        tabKey: "standalone",
        panelKey: null,
      });
    }
  }, [parentObservesContext, threadKey, document, nodeId, workspaceScope, source, observeContext]);

  useLayoutEffect(() => {
    observeEditorText(editorText);
  }, [editorText, observeEditorText]);

  useLayoutEffect(() => {
    if (prevThreadKeyRef.current !== threadKey) {
      prevThreadKeyRef.current = threadKey;
      prevCollapsedRef.current = collapsed;
      prevMessageCountRef.current = bucket.messages.length;
      prevPendingRef.current = bucket.pending;
      isNearBottomRef.current = true;
      if (!collapsed) {
        delete pendingScrollWhileCollapsedRef.current[threadKey];
        const region = scrollRegionRef.current;
        if (region) {
          region.scrollTop = region.scrollHeight;
        }
      }
      return;
    }

    const messageAppended = bucket.messages.length > prevMessageCountRef.current;
    const pendingStarted = bucket.pending && !prevPendingRef.current;
    const expandedNow = prevCollapsedRef.current && !collapsed;
    prevMessageCountRef.current = bucket.messages.length;
    prevPendingRef.current = bucket.pending;
    prevCollapsedRef.current = collapsed;

    if (bucket.messages.length === 0) {
      isNearBottomRef.current = true;
      delete pendingScrollWhileCollapsedRef.current[threadKey];
      return;
    }

    if (collapsed) {
      if (messageAppended || pendingStarted) {
        pendingScrollWhileCollapsedRef.current[threadKey] = true;
      }
      return;
    }

    const hadUpdatesWhileCollapsed = Boolean(pendingScrollWhileCollapsedRef.current[threadKey]);
    if (hadUpdatesWhileCollapsed) {
      delete pendingScrollWhileCollapsedRef.current[threadKey];
    }

    if (
      ((messageAppended || pendingStarted) && isNearBottomRef.current) ||
      (expandedNow && hadUpdatesWhileCollapsed && isNearBottomRef.current)
    ) {
      const region = scrollRegionRef.current;
      if (region) {
        region.scrollTop = region.scrollHeight;
      }
    }
  }, [threadKey, bucket.messages.length, bucket.pending, collapsed]);

  async function send(rawText: string) {
    const text = rawText.trim();
    if (!text || text.length > 4000 || !selectedNode) return;

    const store = useAdventureAssistantStore.getState();
    const current = store.threads[threadKey] ?? EMPTY_ASSISTANT_BUCKET;
    if (current.pending) return;

    const startGeneration = store.generation;
    const isCurrentSession = () =>
      useAdventureAssistantStore.getState().generation === startGeneration;

    if (collapsed) {
      setCollapsedByThread((prev) => (prev[threadKey] ? { ...prev, [threadKey]: false } : prev));
      isNearBottomRef.current = true;
    }

    const requestSeq = current.seq + 1;
    const requestContextToken = store.contextToken;
    useAdventureAssistantStore.setState((state) => {
      const latest = state.threads[threadKey] ?? EMPTY_ASSISTANT_BUCKET;
      return { threads: { ...state.threads, [threadKey]: { ...latest, seq: requestSeq } } };
    });

    const targetNode = selectedNode;
    const snapshot: AssistantContextSnapshot = {
      document,
      source,
      nodeId: targetNode.id,
      workspaceScope,
      editorText,
      threadKey,
      requestSeq,
      contextToken: requestContextToken,
    };

    const history: AssistantHistoryEntry[] = current.messages.slice(-20).map((item) => ({
      role: item.role,
      content: truncateHistoryContent(item.content),
      node_id: item.nodeId,
    }));

    store.append(threadKey, {
      id: newRequestKey(),
      role: "user",
      nodeId: targetNode.id,
      nodeTitle: targetNode.title,
      content: text,
    });
    store.setError(threadKey, null);
    store.setPending(threadKey, true);

    try {
      const reply = await authoring.proposeAdventureEdit({
        source: buildApiSource(source, document),
        node_id: targetNode.id,
        message: text,
        history,
        workspace: workspace ? { scope: workspace.scope, editor_text: workspace.editor_text ?? null } : null,
      });
      if (!isCurrentSession()) return;

      const expectedRev = expectedBaseRevision(source);
      const validToken =
        typeof reply.snapshot_token === "string" && reply.snapshot_token.trim().length > 0;
      const validProposalPayload =
        reply.status !== "proposal_ready" ||
        (Boolean(reply.proposal) && isPlainRecord(reply.proposal?.candidate_document));

      if (
        reply.node_id !== targetNode.id ||
        reply.base_revision !== expectedRev ||
        !validToken ||
        !validProposalPayload
      ) {
        store.setError(threadKey, "Ответ помощника не соответствует запросу. Повторите запрос.");
        return;
      }

      const replyNodeTitle = findNodeTitle(document, reply.node_id) ?? targetNode.title;
      store.append(threadKey, {
        id: newRequestKey(),
        role: "assistant",
        nodeId: reply.node_id,
        nodeTitle: replyNodeTitle,
        content: reply.message,
        status: reply.status,
        issues: reply.issues ?? [],
        proposal:
          reply.status === "proposal_ready" && reply.proposal
            ? {
                scope: reply.proposal.scope,
                preview: reply.proposal.preview,
                candidateDocument: reply.proposal.candidate_document,
                remainingIssues: reply.proposal.remaining_issues ?? [],
                snapshotToken: reply.snapshot_token,
                status: "pending",
                snapshot,
              }
            : undefined,
      });
    } catch (err) {
      if (!isCurrentSession()) return;
      store.setError(threadKey, extractApiErrorMessage(err));
    } finally {
      if (isCurrentSession()) store.setPending(threadKey, false);
    }
  }

  const trimmedRequestText = request?.text.trim() ?? "";
  const hasQueuedRequest = Boolean(
    request &&
      request.id > lastRequestId.current &&
      trimmedRequestText.length > 0 &&
      trimmedRequestText.length <= 4000,
  );

  useEffect(() => {
    if (!request || request.id <= lastRequestId.current) return;
    const trimmed = request.text.trim();
    if (!trimmed || trimmed.length > 4000) {
      lastRequestId.current = request.id;
      onConsumeRequest?.(request.id);
      return;
    }
    if (!selectedNode || bucket.pending) return;
    const current =
      useAdventureAssistantStore.getState().threads[threadKey] ?? EMPTY_ASSISTANT_BUCKET;
    if (current.pending) return;
    lastRequestId.current = request.id;
    onConsumeRequest?.(request.id);
    void send(request.text);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request, bucket.pending, selectedNode, threadKey]);

  useEffect(() => {
    if (openSignal === 0 || openSignal === lastOpenSignal.current) return;
    lastOpenSignal.current = openSignal;
    const latestPending =
      useAdventureAssistantStore.getState().threads[threadKey]?.pending ?? false;
    if (inputRef.current && !inputRef.current.disabled && !latestPending && selectedNode) {
      inputRef.current.focus();
    } else {
      headingRef.current?.focus();
    }
  }, [openSignal, threadKey, selectedNode]);

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedNode || !input.trim()) return;
    const text = input;
    setInput("");
    void send(text);
  }

  function handleApply(messageId: string) {
    const state = useAdventureAssistantStore.getState();
    const currentBucket = state.threads[threadKey] ?? EMPTY_ASSISTANT_BUCKET;
    const latestMsg = currentBucket.messages.find((m) => m.id === messageId);
    const latestProposal = latestMsg?.proposal;
    if (!latestProposal || latestProposal.status !== "pending") return;

    const freshCurrent: AssistantContextSnapshot = {
      document,
      source,
      nodeId,
      workspaceScope,
      editorText,
      threadKey,
      requestSeq: currentBucket.seq,
      contextToken: state.contextToken,
    };

    if (isProposalStale(latestProposal, freshCurrent)) {
      setFeedback((prev) => ({ ...prev, [messageId]: STALE_PROPOSAL_MESSAGE }));
      return;
    }

    const result = onApplyDocument(latestProposal.candidateDocument, {
      snapshot: latestProposal.snapshot,
      proposalScope: latestProposal.scope,
      snapshotToken: latestProposal.snapshotToken,
    });

    if (!result.ok) {
      if (result.message) {
        setFeedback((prev) => ({ ...prev, [messageId]: result.message! }));
      }
      return;
    }

    setFeedback((prev) => {
      const next = { ...prev };
      delete next[messageId];
      return next;
    });
    useAdventureAssistantStore
      .getState()
      .updateProposal(threadKey, messageId, (cur) => ({ ...cur, status: "applied" }));
  }

  function handleReject(messageId: string) {
    const state = useAdventureAssistantStore.getState();
    const latestMsg = (state.threads[threadKey] ?? EMPTY_ASSISTANT_BUCKET).messages.find(
      (m) => m.id === messageId,
    );
    if (!latestMsg?.proposal || latestMsg.proposal.status !== "pending") return;

    setFeedback((prev) => {
      const next = { ...prev };
      delete next[messageId];
      return next;
    });
    state.updateProposal(threadKey, messageId, (cur) => ({ ...cur, status: "rejected" }));
  }

  function handleClearHistory() {
    if (bucket.pending) return;
    useAdventureAssistantStore.getState().clearThread(threadKey);
    setFeedback({});
    setCollapsedByThread((prev) => (prev[threadKey] ? { ...prev, [threadKey]: false } : prev));
    isNearBottomRef.current = true;
  }

  return (
    <section
      aria-label="Помощник ИИ"
      className={`min-w-0 space-y-3 rounded-2xl border border-line bg-surface p-4 text-sm${
        className ? ` ${className}` : ""
      }`}
    >
      <div className="space-y-1">
        <div className="min-w-0">
          <h3 ref={headingRef} tabIndex={-1} className="font-heading text-base text-ink outline-none">
            Помощник ИИ
          </h3>
          <p className="mt-0.5 truncate text-xs text-muted">
            {selectedNode
              ? `Фокус: ${selectedNode.title} · ${selectedNode.id}`
              : "Выберите узел на графе"}
            {workspace && (
              <span>
                {" "}
                · Черновик JSON ({workspace.scope === "node" ? "узел" : "весь документ"})
              </span>
            )}
          </p>
        </div>
        {bucket.messages.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={bucket.pending}
              title={bucket.pending ? "Дождитесь ответа помощника, чтобы очистить историю" : undefined}
              onClick={handleClearHistory}
              className="btn px-2.5 py-1 text-xs disabled:opacity-50"
            >
              Очистить историю
            </button>
            <button
              type="button"
              aria-expanded={!collapsed}
              aria-controls={historyId}
              onClick={() =>
                setCollapsedByThread((prev) => ({ ...prev, [threadKey]: !collapsed }))
              }
              className="btn px-2.5 py-1 text-xs"
            >
              {collapsed ? "Развернуть историю" : "Свернуть историю"}
            </button>
          </div>
        )}
        <p className="text-xs text-muted">
          Выбранный узел — фокус разговора; при необходимости помощник предложит согласованные правки по
          всему документу. Документ меняется только после нажатия «Применить».
        </p>
      </div>

      {bucket.messages.length > 0 && (
        <div
          ref={scrollRegionRef}
          id={historyId}
          role="region"
          tabIndex={0}
          aria-label="История сообщений помощника"
          hidden={collapsed}
          onScroll={handleScroll}
          className={
            collapsed
              ? "hidden"
              : "max-h-[60vh] sm:max-h-96 min-w-0 space-y-2 overflow-y-auto overscroll-contain pr-1"
          }
        >
          {bucket.messages.map((item) => {
            const prop = item.proposal;
            const proposalStale = prop ? isProposalStale(prop, currentSnapshot) : false;

            return (
              <article
                key={item.id}
                className={`min-w-0 space-y-2 rounded-xl border p-3 text-xs ${
                  item.role === "user" ? "border-accent/40 bg-accent/10" : "border-line bg-raised"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
                  <span>{item.role === "user" ? "Вы" : "Помощник"}</span>
                  {onSelectNode ? (
                    <button
                      type="button"
                      onClick={() => onSelectNode(item.nodeId)}
                      className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px] text-ink-2 hover:border-accent"
                    >
                      Узел: {item.nodeTitle} · {item.nodeId}
                    </button>
                  ) : (
                    <span className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px] text-ink-2">
                      Узел: {item.nodeTitle} · {item.nodeId}
                    </span>
                  )}
                </div>

                <p className="whitespace-pre-wrap break-words text-ink">{item.content}</p>

                {item.status === "needs_clarification" && (
                  <p role="status" className="text-[11px] font-medium text-accent">
                    Нужно уточнение
                  </p>
                )}

                {item.status === "validation_failed" && (
                  <IssueList
                    issues={item.issues ?? []}
                    title="Предложение не прошло проверку:"
                    tone="error"
                  />
                )}

                {item.status !== "validation_failed" && item.issues && item.issues.length > 0 && (
                  <IssueList issues={item.issues} title="Замечания:" tone="error" />
                )}

                {item.status === "proposal_ready" && prop && (
                  <div className="min-w-0 space-y-2 rounded-xl border border-line bg-surface p-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-ink">
                        Предложение изменений ({prop.scope === "node" ? "узел" : "весь документ"})
                      </span>
                      <span className="rounded bg-raised px-2 py-0.5 text-[11px] text-muted">
                        {PROPOSAL_STATUS_LABELS[prop.status]}
                      </span>
                    </div>

                    <p className="text-muted">
                      {prop.preview.length ? `Изменений: ${prop.preview.length}` : "Изменений в документе нет."}
                    </p>
                    <button type="button" aria-haspopup="dialog"
                      onClick={(event) => setReview({ threadKey, id: item.id, trigger: event.currentTarget })}
                      className="btn w-full border-accent/50 px-3 py-2 text-xs font-semibold text-ink">
                      Посмотреть изменения
                    </button>

                    <IssueList
                      issues={prop.remainingIssues}
                      title="Оставшиеся ошибки документа:"
                      tone="warn"
                    />

                    {feedback[item.id] && (
                      <p role="alert" className="text-bad">
                        {feedback[item.id]}
                      </p>
                    )}

                    {prop.status === "pending" && proposalStale && (
                      <p role="status" className="text-xs text-muted">
                        {STALE_PROPOSAL_MESSAGE}
                      </p>
                    )}

                    {prop.status === "pending" && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        <button
                          type="button"
                          disabled={proposalStale}
                          title={proposalStale ? STALE_PROPOSAL_MESSAGE : undefined}
                          onClick={() => handleApply(item.id)}
                          className="btn btn-primary px-2.5 py-1 text-xs disabled:opacity-50"
                        >
                          Применить
                        </button>
                        <button
                          type="button"
                          onClick={() => handleReject(item.id)}
                          className="btn px-2.5 py-1 text-xs text-bad"
                        >
                          Отклонить
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}

      {bucket.pending && (
        <p role="status" className="text-xs text-muted">
          Помощник думает…
          {hasQueuedRequest
            ? " Следующий запрос в очереди и отправится после текущего ответа."
            : null}
        </p>
      )}

      {bucket.error && (
        <p role="alert" className="rounded-lg border border-bad/40 bg-ember-bg p-2.5 text-xs text-bad">
          {bucket.error}
        </p>
      )}

      {review && reviewMessage?.proposal && (
        <ProposalReview key={`${threadKey}:${review.id}`} message={reviewMessage} proposal={reviewMessage.proposal}
          trigger={review.trigger} onClose={() => setReview(null)} />
      )}

      <form onSubmit={handleSubmit} className="space-y-1.5">
        <textarea
          ref={inputRef}
          rows={2}
          maxLength={4000}
          aria-label="Сообщение помощнику ИИ"
          placeholder={
            selectedNode
              ? `Опишите задачу или правку для «${selectedNode.title}» (или всего приключения)…`
              : "Выберите узел, чтобы задать вопрос"
          }
          disabled={!selectedNode || bucket.pending}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          className="field px-2.5 py-1.5 text-xs"
        />
        <div className={`flex flex-wrap items-center gap-1.5 ${onClose ? "justify-between" : "justify-end"}`}>
          {onClose && (
            <button
              type="button"
              aria-label="Закрыть помощника"
              onClick={onClose}
              className="btn px-2.5 py-1 text-xs"
            >
              Закрыть
            </button>
          )}
          <button
            type="submit"
            disabled={!selectedNode || bucket.pending || !input.trim()}
            className="btn btn-primary px-3 py-1.5 text-xs disabled:opacity-50"
          >
            {bucket.pending ? "Отправка…" : "Спросить"}
          </button>
        </div>
      </form>
    </section>
  );
}
