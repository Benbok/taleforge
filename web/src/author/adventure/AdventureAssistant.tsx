import { useState } from "react";
import { create } from "zustand";
import { ApiError } from "../../lib/api";
import {
  authoring,
  newRequestKey,
  type AdventureAssistantHistoryEntry,
  type AdventureAssistantSource,
  type AdventureNodeFieldChange,
} from "../../lib/authoring";
import { useSession } from "../../stores/session";
import type { AdventureDocumentV2, StoryNodeV2 } from "./adventureDocument";

export type AssistantSourceRef =
  | { kind: "preview" }
  | { kind: "draft"; draftId: string; baseRevision: number }
  | { kind: "project"; projectId: string; baseRevision: number };

export type AppliedNodeChange = AdventureNodeFieldChange & {
  appliedLineIndex: number | null;
  insertedLine?: boolean;
};

export type AssistantProposalState = {
  nodeId: string;
  nodeTitle: string;
  baseRevision: number;
  changes: AdventureNodeFieldChange[];
  status: "pending" | "applied" | "rejected" | "reverted";
  appliedChanges?: AppliedNodeChange[];
  draftEdits?: Record<number, string>;
};

export type AssistantThreadMessage = {
  id: string;
  role: "user" | "assistant";
  nodeId: string;
  nodeTitle: string;
  content: string;
  proposal?: AssistantProposalState;
};

type ThreadBucket = {
  messages: AssistantThreadMessage[];
  pending: boolean;
  error: { message: string; failedText: string; nodeId: string } | null;
};

const EMPTY_BUCKET: ThreadBucket = { messages: [], pending: false, error: null };

type AdventureAssistantStore = {
  threads: Record<string, ThreadBucket>;
  generation: number;
  ensureKey: (key: string) => ThreadBucket;
  setPending: (key: string, pending: boolean) => void;
  setError: (key: string, error: ThreadBucket["error"]) => void;
  appendMessage: (key: string, msg: AssistantThreadMessage) => void;
  updateProposal: (
    key: string,
    msgId: string,
    updater: (proposal: AssistantProposalState) => AssistantProposalState,
  ) => void;
  clearAll: () => void;
};

export const useAdventureAssistantStore = create<AdventureAssistantStore>((set, get) => ({
  threads: {},
  generation: 0,

  ensureKey(key) {
    return get().threads[key] ?? EMPTY_BUCKET;
  },

  setPending(key, pending) {
    set((state) => {
      const cur = state.threads[key] ?? EMPTY_BUCKET;
      return { threads: { ...state.threads, [key]: { ...cur, pending } } };
    });
  },

  setError(key, error) {
    set((state) => {
      const cur = state.threads[key] ?? EMPTY_BUCKET;
      return { threads: { ...state.threads, [key]: { ...cur, error } } };
    });
  },

  appendMessage(key, msg) {
    set((state) => {
      const cur = state.threads[key] ?? EMPTY_BUCKET;
      return {
        threads: {
          ...state.threads,
          [key]: { ...cur, messages: [...cur.messages, msg] },
        },
      };
    });
  },

  updateProposal(key, msgId, updater) {
    set((state) => {
      const cur = state.threads[key];
      if (!cur) return state;
      return {
        threads: {
          ...state.threads,
          [key]: {
            ...cur,
            messages: cur.messages.map((m) =>
              m.id === msgId && m.proposal ? { ...m, proposal: updater(m.proposal) } : m,
            ),
          },
        },
      };
    });
  },

  clearAll() {
    set((state) => ({ threads: {}, generation: state.generation + 1 }));
  },
}));

const FIELD_LABELS: Record<AdventureNodeFieldChange["field"], string> = {
  title: "Заголовок",
  description: "Описание",
  objective: "Задача сцены",
  author_notes: "Заметки мастеру",
  npc_line: "Реплика NPC",
};

function findNodeInDocument(document: AdventureDocumentV2, nodeId: string): StoryNodeV2 | null {
  for (const turn of document.adventure.turns) {
    const found = turn.nodes.find((n) => n.id === nodeId);
    if (found) return found;
  }
  return null;
}

function readNodeFieldValue(node: StoryNodeV2, change: AdventureNodeFieldChange): string | null {
  if (change.field === "title") return node.title;
  if (change.field === "description") return node.description;
  if (change.field === "objective") return node.kind === "scene" ? node.objective : null;
  if (change.field === "author_notes") return node.kind === "scene" ? (node.author_notes ?? "") : null;
  if (node.kind === "ending") return null;
  if (change.line_index !== null) {
    const line = node.npc_lines[change.line_index];
    return line && line.npc_id === change.npc_id ? line.text : null;
  }
  const existing = node.npc_lines.find((line) => line.npc_id === change.npc_id);
  return existing ? existing.text : "";
}

type ConflictItem = {
  changeIndex: number;
  change: AdventureNodeFieldChange;
  expectedBefore: string;
  currentValue: string | null;
  proposedAfter: string;
};

function effectiveAfterFor(proposal: AssistantProposalState, idx: number): string {
  const edited = proposal.draftEdits?.[idx];
  return (edited !== undefined ? edited : proposal.changes[idx].after).trim();
}

function applyProposalChanges(
  document: AdventureDocumentV2,
  proposal: AssistantProposalState,
  confirmed: ConflictItem[] = [],
):
  | { ok: true; nextDocument: AdventureDocumentV2; appliedChanges: AppliedNodeChange[] }
  | { ok: false; reason: "missing_node" | "invalid" | "conflict"; conflicts: ConflictItem[]; errorText?: string } {
  const targetNode = findNodeInDocument(document, proposal.nodeId);
  if (!targetNode) {
    return {
      ok: false,
      reason: "missing_node",
      conflicts: [],
      errorText: `Узел «${proposal.nodeId}» больше не найден в документе.`,
    };
  }

  for (let i = 0; i < proposal.changes.length; i++) {
    const change = proposal.changes[i];
    const val = effectiveAfterFor(proposal, i);
    if (!val) {
      return {
        ok: false,
        reason: "invalid",
        conflicts: [],
        errorText: "Текст предложения не должен быть пустым.",
      };
    }
    if (change.field === "objective" && targetNode.kind !== "scene") {
      return {
        ok: false,
        reason: "invalid",
        conflicts: [],
        errorText: "Поле «Задача сцены» доступно только для узла типа «Сцена».",
      };
    }
    if (change.field === "author_notes" && targetNode.kind !== "scene") {
      return { ok: false, reason: "invalid", conflicts: [], errorText: "Заметки мастеру доступны только в сцене." };
    }
    if (change.field === "npc_line" && (
      targetNode.kind === "ending" ||
      !change.npc_id ||
      !targetNode.npc_ids.includes(change.npc_id) ||
      !document.world.npcs.some((npc) => npc.id === change.npc_id) ||
      readNodeFieldValue(targetNode, change) === null
    )) {
      return {
        ok: false,
        reason: "invalid",
        conflicts: [],
        errorText: "Персонаж или выбранная реплика больше недоступны в этом узле.",
      };
    }
  }

  const conflicts: ConflictItem[] = [];
  proposal.changes.forEach((change, idx) => {
    const currentValue = readNodeFieldValue(targetNode, change);
    const proposedAfter = effectiveAfterFor(proposal, idx);
    if (currentValue !== change.before) {
      conflicts.push({ changeIndex: idx, change, expectedBefore: change.before, currentValue, proposedAfter });
    }
  });
  const hasUnconfirmedConflict = conflicts.some((conflict) => !confirmed.some((item) =>
    item.changeIndex === conflict.changeIndex &&
    item.currentValue === conflict.currentValue &&
    item.proposedAfter === conflict.proposedAfter
  ));
  if (hasUnconfirmedConflict) {
    return { ok: false, reason: "conflict", conflicts };
  }

  let updatedNode: StoryNodeV2 = targetNode;
  const appliedChanges: AppliedNodeChange[] = [];

  proposal.changes.forEach((change, idx) => {
    const nextValue = effectiveAfterFor(proposal, idx);
    const currentBefore = readNodeFieldValue(updatedNode, change) ?? "";
    if (change.field === "title") {
      updatedNode = { ...updatedNode, title: nextValue };
      appliedChanges.push({ ...change, before: currentBefore, after: nextValue, appliedLineIndex: null });
    } else if (change.field === "description") {
      updatedNode = { ...updatedNode, description: nextValue };
      appliedChanges.push({ ...change, before: currentBefore, after: nextValue, appliedLineIndex: null });
    } else if (change.field === "objective" && updatedNode.kind === "scene") {
      updatedNode = { ...updatedNode, objective: nextValue };
      appliedChanges.push({ ...change, before: currentBefore, after: nextValue, appliedLineIndex: null });
    } else if (change.field === "author_notes" && updatedNode.kind === "scene") {
      updatedNode = { ...updatedNode, author_notes: nextValue };
      appliedChanges.push({ ...change, before: currentBefore, after: nextValue, appliedLineIndex: null });
    } else if (change.field === "npc_line" && updatedNode.kind !== "ending" && change.npc_id) {
      const lines = [...updatedNode.npc_lines];
      const existingIndex = change.line_index ?? lines.findIndex((line) => line.npc_id === change.npc_id);
      const insertedLine = existingIndex < 0;
      const appliedLineIndex = insertedLine ? lines.length : existingIndex;
      if (insertedLine) {
        lines.push({ npc_id: change.npc_id, text: nextValue });
      } else {
        lines[appliedLineIndex] = { ...lines[appliedLineIndex], text: nextValue };
      }
      updatedNode = { ...updatedNode, npc_lines: lines };
      appliedChanges.push({ ...change, before: currentBefore, after: nextValue, appliedLineIndex, insertedLine });
    }
  });

  const nextDocument: AdventureDocumentV2 = {
    ...document,
    adventure: {
      ...document.adventure,
      turns: document.adventure.turns.map((turn) => ({
        ...turn,
        nodes: turn.nodes.map((node) => (node.id === proposal.nodeId ? updatedNode : node)),
      })),
    },
  };
  return { ok: true, nextDocument, appliedChanges };
}

function revertAppliedProposal(
  document: AdventureDocumentV2,
  proposal: AssistantProposalState,
): { ok: true; nextDocument: AdventureDocumentV2 } | { ok: false; errorText: string } {
  const targetNode = findNodeInDocument(document, proposal.nodeId);
  if (!targetNode) {
    return { ok: false, errorText: `Узел «${proposal.nodeId}» не найден — отмена невозможна.` };
  }
  const applied = proposal.appliedChanges;
  if (!applied || applied.length === 0) {
    return { ok: false, errorText: "Нет данных о применённых полях для отмены." };
  }

  for (const item of applied) {
    if (item.field === "title" && targetNode.title !== item.after) {
      return { ok: false, errorText: "Поле «Заголовок» уже редактировалось после применения, отмена заблокирована." };
    }
    if (item.field === "description" && targetNode.description !== item.after) {
      return { ok: false, errorText: "Поле «Описание» уже редактировалось после применения, отмена заблокирована." };
    }
    if (item.field === "objective" && (targetNode.kind !== "scene" || targetNode.objective !== item.after)) {
      return { ok: false, errorText: "Поле «Задача сцены» уже редактировалось после применения, отмена заблокирована." };
    }
    if (item.field === "author_notes" && readNodeFieldValue(targetNode, item) !== item.after) {
      return { ok: false, errorText: "Заметки мастеру уже редактировались после применения, отмена заблокирована." };
    }
    if (item.field === "npc_line") {
      if (targetNode.kind === "ending" || item.appliedLineIndex === null) {
        return { ok: false, errorText: "Реплика NPC изменилась после применения, отмена заблокирована." };
      }
      const line = targetNode.npc_lines[item.appliedLineIndex];
      if (!line || line.npc_id !== item.npc_id || line.text !== item.after) {
        return { ok: false, errorText: "Реплика NPC уже редактировалась после применения, отмена заблокирована." };
      }
    }
  }

  let updatedNode: StoryNodeV2 = targetNode;
  const indicesToRemove: number[] = [];

  for (const item of applied) {
    if (item.field === "title") {
      updatedNode = { ...updatedNode, title: item.before };
    } else if (item.field === "description") {
      updatedNode = { ...updatedNode, description: item.before };
    } else if (item.field === "objective" && updatedNode.kind === "scene") {
      updatedNode = { ...updatedNode, objective: item.before };
    } else if (item.field === "author_notes" && updatedNode.kind === "scene") {
      updatedNode = { ...updatedNode, author_notes: item.before || undefined };
    } else if (item.field === "npc_line" && updatedNode.kind !== "ending" && item.appliedLineIndex !== null) {
      if (item.insertedLine) {
        indicesToRemove.push(item.appliedLineIndex);
      } else {
        updatedNode = {
          ...updatedNode,
          npc_lines: updatedNode.npc_lines.map((l, idx) =>
            idx === item.appliedLineIndex ? { ...l, text: item.before } : l,
          ),
        };
      }
    }
  }

  if (indicesToRemove.length > 0 && updatedNode.kind !== "ending") {
    const removeSet = new Set(indicesToRemove);
    updatedNode = {
      ...updatedNode,
      npc_lines: updatedNode.npc_lines.filter((_, idx) => !removeSet.has(idx)),
    };
  }

  const nextDocument: AdventureDocumentV2 = {
    ...document,
    adventure: {
      ...document.adventure,
      turns: document.adventure.turns.map((turn) => ({
        ...turn,
        nodes: turn.nodes.map((node) => (node.id === proposal.nodeId ? updatedNode : node)),
      })),
    },
  };
  return { ok: true, nextDocument };
}

export default function AdventureAssistant({
  document,
  selectedNode,
  onApplyDocument,
  source,
  historyDocId,
  onClose,
  onSelectNode,
}: {
  document: AdventureDocumentV2;
  selectedNode: StoryNodeV2 | null;
  onApplyDocument: (next: AdventureDocumentV2) => void;
  source: AssistantSourceRef;
  historyDocId: string;
  onClose: () => void;
  onSelectNode?: (nodeId: string) => void;
}) {
  const authorId = useSession((s) => s.user?.id ?? "anon");
  const threadKey = `${authorId}:${historyDocId}`;
  const bucket = useAdventureAssistantStore((s) => s.threads[threadKey] ?? EMPTY_BUCKET);
  const setPending = useAdventureAssistantStore((s) => s.setPending);
  const setError = useAdventureAssistantStore((s) => s.setError);
  const appendMessage = useAdventureAssistantStore((s) => s.appendMessage);
  const updateProposal = useAdventureAssistantStore((s) => s.updateProposal);

  const [draftInput, setDraftInput] = useState("");
  const [editingMsgId, setEditingMsgId] = useState<string | null>(null);
  const [cardConflicts, setCardConflicts] = useState<Record<string, ConflictItem[]>>({});
  const [cardFeedback, setCardFeedback] = useState<Record<string, string>>({});

  function buildApiSource(docSnapshot: AdventureDocumentV2): AdventureAssistantSource {
    if (source.kind === "preview") {
      return { kind: "preview", document: docSnapshot as unknown as Record<string, unknown> };
    }
    if (source.kind === "draft") {
      return {
        kind: "draft",
        draft_id: source.draftId,
        base_revision: source.baseRevision,
        document: docSnapshot as unknown as Record<string, unknown>,
      };
    }
    return {
      kind: "project",
      project_id: source.projectId,
      base_revision: source.baseRevision,
      document: docSnapshot as unknown as Record<string, unknown>,
    };
  }

  async function sendText(rawText: string, targetNode: StoryNodeV2, appendUser = true) {
    const text = rawText.trim();
    const store = useAdventureAssistantStore.getState();
    if (!text || text.length > 4000 || store.threads[threadKey]?.pending) return;
    const isCurrentSession = () => useAdventureAssistantStore.getState().generation === store.generation;

    const historySnapshot: AdventureAssistantHistoryEntry[] = bucket.messages
      .slice(-20)
      .map((item) => ({
        role: item.role,
        content: item.content,
        node_id: item.nodeId,
      }));

    if (appendUser) {
      appendMessage(threadKey, {
        id: newRequestKey(),
        role: "user",
        nodeId: targetNode.id,
        nodeTitle: targetNode.title,
        content: text,
      });
      setDraftInput("");
    }
    setError(threadKey, null);
    setPending(threadKey, true);

    try {
      const reply = await authoring.askAdventureAssistant({
        source: buildApiSource(document),
        node_id: targetNode.id,
        message: text,
        history: historySnapshot,
      });
      if (!isCurrentSession()) return;
      const replyNodeTitle = findNodeInDocument(document, reply.node_id)?.title ?? targetNode.title;
      appendMessage(threadKey, {
        id: newRequestKey(),
        role: "assistant",
        nodeId: reply.node_id,
        nodeTitle: replyNodeTitle,
        content: reply.message,
        proposal: reply.proposal
          ? {
              nodeId: reply.proposal.node_id,
              nodeTitle: findNodeInDocument(document, reply.proposal.node_id)?.title ?? replyNodeTitle,
              baseRevision: reply.proposal.base_revision,
              changes: reply.proposal.changes,
              status: "pending",
            }
          : undefined,
      });
    } catch (err) {
      if (!isCurrentSession()) return;
      const message =
        err instanceof ApiError
          ? err.message
          : "Не удалось получить ответ ассистента. Повторите запрос.";
      setError(threadKey, { message, failedText: text, nodeId: targetNode.id });
    } finally {
      if (isCurrentSession()) setPending(threadKey, false);
    }
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedNode) return;
    void sendText(draftInput, selectedNode, true);
  }

  function handleApply(msgId: string, proposal: AssistantProposalState, force = false) {
    const res = applyProposalChanges(document, proposal, force ? cardConflicts[msgId] : undefined);
    if (!res.ok) {
      if (res.reason === "conflict") {
        setCardConflicts((prev) => ({ ...prev, [msgId]: res.conflicts }));
        setCardFeedback((prev) => ({
          ...prev,
          [msgId]: "Черновик изменился после подготовки предложения. Сверьте поля ниже.",
        }));
      } else {
        setCardConflicts((prev) => ({ ...prev, [msgId]: [] }));
        setCardFeedback((prev) => ({
          ...prev,
          [msgId]: res.errorText ?? "Не удалось применить предложение.",
        }));
      }
      return;
    }

    onApplyDocument(res.nextDocument);
    setCardConflicts((prev) => {
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
    setCardFeedback((prev) => {
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
    if (editingMsgId === msgId) setEditingMsgId(null);
    updateProposal(threadKey, msgId, (p) => ({
      ...p,
      status: "applied",
      appliedChanges: res.appliedChanges,
    }));
  }

  function handleUndoApply(msgId: string, proposal: AssistantProposalState) {
    const res = revertAppliedProposal(document, proposal);
    if (!res.ok) {
      setCardFeedback((prev) => ({ ...prev, [msgId]: res.errorText }));
      return;
    }
    onApplyDocument(res.nextDocument);
    setCardFeedback((prev) => {
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
    updateProposal(threadKey, msgId, (p) => ({
      ...p,
      status: "reverted",
    }));
  }

  return (
    <aside
      aria-label="Ассистент узла"
      className="flex min-w-0 flex-col"
    >
      <div className="flex h-[calc(100dvh-2rem)] min-h-80 w-full flex-col rounded-2xl border border-line bg-surface sm:h-[calc(100dvh-3rem)]">
        <header className="flex items-start justify-between gap-3 border-b border-line p-4">
          <div className="min-w-0">
            <h1 className="font-heading text-lg text-ink">Ассистент узла</h1>
            <p className="mt-0.5 truncate text-xs text-muted">
              {selectedNode
                ? `Узел: ${selectedNode.title} · ${selectedNode.id}`
                : "Выберите узел на графе"}
            </p>
          </div>
          <button
            type="button"
            aria-label="Закрыть ассистент"
            onClick={onClose}
            className="btn shrink-0 px-2.5 py-1 text-xs"
          >
            Закрыть
          </button>
        </header>

        <div className="flex-1 space-y-3 overflow-y-auto p-4 text-sm">
          {bucket.messages.length === 0 && (
            <p className="rounded-xl border border-line bg-raised p-3 text-xs text-muted">
              Опишите, что нужно улучшить в выбранном узле: заголовок, описание, задачу сцены или реплики существующих NPC.
            </p>
          )}

          {bucket.messages.map((item) => {
            const prop = item.proposal;
            const isEditing = editingMsgId === item.id;
            const conflicts = cardConflicts[item.id] ?? [];
            const feedback = cardFeedback[item.id];
            const hasEmptyEdit =
              prop?.changes.some((_, idx) => !effectiveAfterFor(prop, idx)) ?? false;

            return (
              <article
                key={item.id}
                className={`space-y-2 rounded-xl border p-3 ${
                  item.role === "user"
                    ? "border-accent/40 bg-accent/10"
                    : "border-line bg-raised"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
                  <span>{item.role === "user" ? "Вы" : "Ассистент"}</span>
                  <button
                    type="button"
                    onClick={() => onSelectNode?.(item.nodeId)}
                    className="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px] text-ink-2 hover:border-accent"
                  >
                    Узел: {item.nodeTitle} · {item.nodeId}
                  </button>
                </div>
                <p className="whitespace-pre-wrap text-xs text-ink">{item.content}</p>

                {prop && (
                  <div
                    className="space-y-2.5 rounded-xl border border-line bg-surface p-3 text-xs"
                    aria-label={`Предложение для узла ${prop.nodeTitle}`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-ink">
                        Правки узла: {prop.nodeTitle} ({prop.nodeId})
                      </span>
                      <span className="rounded bg-raised px-2 py-0.5 text-[11px] text-muted">
                        {prop.status === "applied"
                          ? "Применено"
                          : prop.status === "rejected"
                            ? "Отклонено"
                            : prop.status === "reverted"
                              ? "Отменено"
                              : `Ревизия ${prop.baseRevision}`}
                      </span>
                    </div>

                    <div className="space-y-2">
                      {prop.changes.map((change, idx) => {
                        const label =
                          change.field === "npc_line"
                            ? `${FIELD_LABELS.npc_line}: ${change.npc_title ?? change.npc_id}`
                            : FIELD_LABELS[change.field];
                        const editedValue = prop.draftEdits?.[idx] ?? change.after;
                        return (
                          <div key={idx} className="space-y-1 rounded-lg border border-line bg-raised p-2">
                            <p className="font-semibold text-ink">{label}</p>
                            <div className="text-muted">
                              <span className="font-medium">Было:</span>{" "}
                              <span>{change.before || "(нет реплики)"}</span>
                            </div>
                            <div className="text-ink">
                              <span className="font-medium">Станет:</span>{" "}
                              {isEditing ? (
                                <textarea
                                  rows={2}
                                  aria-label={`Редактировать: ${label}`}
                                  value={editedValue}
                                  onChange={(e) => {
                                    const val = e.target.value;
                                    updateProposal(threadKey, item.id, (cur) => ({
                                      ...cur,
                                      draftEdits: { ...(cur.draftEdits ?? {}), [idx]: val },
                                    }));
                                  }}
                                  className="field mt-1 px-2 py-1 text-xs"
                                />
                              ) : (
                                <span>{editedValue}</span>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    {conflicts.length > 0 && (
                      <div
                        role="alert"
                        className="space-y-1.5 rounded-lg border border-bad/40 bg-ember-bg p-2.5 text-xs text-bad"
                      >
                        <p className="font-semibold">
                          Поле изменилось в черновике. Текущий текст сохранён:
                        </p>
                        {conflicts.map((c, idx) => (
                          <div key={idx} className="space-y-0.5 text-ink">
                            <p className="font-medium">
                              {c.change.field === "npc_line"
                                ? `${FIELD_LABELS.npc_line}: ${c.change.npc_title ?? c.change.npc_id}`
                                : FIELD_LABELS[c.change.field]}
                            </p>
                            <p className="text-muted">Ожидалось: {c.expectedBefore || "(пусто)"}</p>
                            <p>Сейчас в черновике: {c.currentValue ?? "(удалено)"}</p>
                            <p className="text-accent">Предложение: {c.proposedAfter}</p>
                          </div>
                        ))}
                      </div>
                    )}

                    {feedback && conflicts.length === 0 && (
                      <p role="alert" className="text-xs text-bad">
                        {feedback}
                      </p>
                    )}

                    {prop.status === "pending" && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {conflicts.length > 0 ? (
                          <button
                            type="button"
                            disabled={hasEmptyEdit}
                            onClick={() => handleApply(item.id, prop, true)}
                            className="btn btn-primary px-2.5 py-1 text-xs disabled:opacity-50"
                          >
                            Заменить текущим предложением
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={hasEmptyEdit}
                            onClick={() => handleApply(item.id, prop, false)}
                            className="btn btn-primary px-2.5 py-1 text-xs disabled:opacity-50"
                          >
                            Применить к черновику
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setEditingMsgId(isEditing ? null : item.id)}
                          className="btn px-2.5 py-1 text-xs"
                        >
                          {isEditing ? "Готово" : "Редактировать"}
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setEditingMsgId(null);
                            setCardConflicts((prev) => {
                              const next = { ...prev };
                              delete next[item.id];
                              return next;
                            });
                            setCardFeedback((prev) => {
                              const next = { ...prev };
                              delete next[item.id];
                              return next;
                            });
                            updateProposal(threadKey, item.id, (p) => ({ ...p, status: "rejected" }));
                          }}
                          className="btn px-2.5 py-1 text-xs text-bad"
                        >
                          Отклонить
                        </button>
                      </div>
                    )}

                    {prop.status === "applied" && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        <button
                          type="button"
                          onClick={() => handleUndoApply(item.id, prop)}
                          className="btn px-2.5 py-1 text-xs"
                        >
                          Отменить применение
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </article>
            );
          })}

          {bucket.pending && (
            <p role="status" className="text-xs text-muted">
              Ассистент готовит ответ…
            </p>
          )}

          {bucket.error && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-bad/40 bg-ember-bg p-3 text-xs text-bad"
            >
              <span>{bucket.error.message}</span>
              <button
                type="button"
                onClick={() => {
                  const errNode =
                    findNodeInDocument(document, bucket.error!.nodeId) ?? selectedNode;
                  if (errNode) {
                    void sendText(bucket.error!.failedText, errNode, false);
                  }
                }}
                className="btn px-2.5 py-1 text-xs text-ink"
              >
                Повторить
              </button>
            </div>
          )}
        </div>

        <form onSubmit={handleSubmit} className="space-y-2 border-t border-line p-3">
          <textarea
            maxLength={4000}
            rows={2}
            aria-label="Сообщение ассистенту"
            placeholder={
              selectedNode
                ? `Уточните или попросите правку для узла «${selectedNode.title}»…`
                : "Выберите узел, чтобы начать обсуждение"
            }
            disabled={!selectedNode || bucket.pending}
            value={draftInput}
            onChange={(e) => setDraftInput(e.target.value)}
            className="field px-2.5 py-1.5 text-xs"
          />
          <div className="flex justify-end">
            <button
              type="submit"
              disabled={!selectedNode || bucket.pending || !draftInput.trim()}
              className="btn btn-primary px-3 py-1.5 text-xs disabled:opacity-50"
            >
              {bucket.pending ? "Отправка…" : "Отправить"}
            </button>
          </div>
        </form>
      </div>
    </aside>
  );
}
