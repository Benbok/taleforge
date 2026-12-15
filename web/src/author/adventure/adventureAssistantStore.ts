import { create } from "zustand";

import type {
  AdventureProposalIssue,
  AdventureProposalReply,
  GraphEditDelta,
} from "../../lib/authoring";
import type { AdventureDocumentV2 } from "./adventureDocument";
import type { JsonEditScope } from "./adventureJsonEdit";
import { assistantSourceKey, type AssistantSourceRef } from "./assistantSource";

export const STALE_PROPOSAL_MESSAGE =
  "Контекст изменился после ответа — попросите помощника проверить заново.";

export const HISTORY_CONTENT_LIMIT = 3900;

export function truncateHistoryContent(content: string): string {
  if (content.length <= HISTORY_CONTENT_LIMIT) return content;
  let end = HISTORY_CONTENT_LIMIT - 1;
  const last = content.charCodeAt(end - 1);
  const next = content.charCodeAt(end);
  // Не разрезаем суррогатную пару: иначе в JSON уйдёт одиночный суррогат.
  if (last >= 0xd800 && last <= 0xdbff && next >= 0xdc00 && next <= 0xdfff) {
    end -= 1;
  }
  return `${content.slice(0, end)}…`;
}

export function adventureAssistantThreadKey(authorId: string, historyDocId: string): string {
  return `${authorId}:${historyDocId}`;
}

export type AssistantContextSnapshot = {
  document: AdventureDocumentV2;
  source: AssistantSourceRef;
  nodeId: string;
  workspaceScope: JsonEditScope | null;
  editorText: string | null;
  threadKey: string;
  requestSeq: number;
  contextToken: number;
};

export type AssistantObservedContext = {
  threadKey: string;
  document: AdventureDocumentV2;
  nodeId: string;
  scope: JsonEditScope;
  sourceKey: string;
  tabKey: string;
  /** Видимая панель: null — панель узла, иначе идентификатор открытого перехода. */
  panelKey: string | null;
};

function sameObservedContext(
  a: AssistantObservedContext | null,
  b: AssistantObservedContext,
): boolean {
  if (!a) return false;
  return (
    a.threadKey === b.threadKey &&
    a.document === b.document &&
    a.nodeId === b.nodeId &&
    a.scope === b.scope &&
    a.sourceKey === b.sourceKey &&
    a.tabKey === b.tabKey &&
    a.panelKey === b.panelKey
  );
}

export function isProposalStale(
  proposal: AssistantProposalState,
  current: AssistantContextSnapshot,
): boolean {
  return (
    proposal.snapshot.document !== current.document ||
    assistantSourceKey(proposal.snapshot.source) !== assistantSourceKey(current.source) ||
    proposal.snapshot.nodeId !== current.nodeId ||
    proposal.snapshot.workspaceScope !== current.workspaceScope ||
    proposal.snapshot.editorText !== current.editorText ||
    proposal.snapshot.threadKey !== current.threadKey ||
    proposal.snapshot.requestSeq !== current.requestSeq ||
    proposal.snapshot.contextToken !== current.contextToken
  );
}

export type AssistantProposalState = {
  scope: JsonEditScope;
  preview: GraphEditDelta[];
  candidateDocument: Record<string, unknown>;
  remainingIssues: AdventureProposalIssue[];
  snapshotToken: string;
  status: "pending" | "applied" | "rejected";
  snapshot: AssistantContextSnapshot;
};

export type AssistantPanelMessage = {
  id: string;
  role: "user" | "assistant";
  nodeId: string;
  nodeTitle: string;
  content: string;
  status?: AdventureProposalReply["status"];
  issues?: AdventureProposalIssue[];
  proposal?: AssistantProposalState;
};

export type AssistantThreadBucket = {
  messages: AssistantPanelMessage[];
  pending: boolean;
  error: string | null;
  seq: number;
};

export const EMPTY_ASSISTANT_BUCKET: AssistantThreadBucket = {
  messages: [],
  pending: false,
  error: null,
  seq: 0,
};

type AdventureAssistantStore = {
  threads: Record<string, AssistantThreadBucket>;
  generation: number;
  contextToken: number;
  lastContext: AssistantObservedContext | null;
  lastEditorText: string | null;
  observeContext: (context: AssistantObservedContext) => void;
  /** Монотонно инвалидирует предложения при любом изменении текста, включая A → B → A. */
  observeEditorText: (text: string | null) => void;
  bumpContextToken: () => void;
  append: (key: string, message: AssistantPanelMessage) => void;
  setPending: (key: string, pending: boolean) => void;
  setError: (key: string, error: string | null) => void;
  updateProposal: (
    key: string,
    messageId: string,
    updater: (proposal: AssistantProposalState) => AssistantProposalState,
  ) => void;
  clearThread: (key: string) => void;
  clearAll: () => void;
};

export const useAdventureAssistantStore = create<AdventureAssistantStore>((set) => ({
  threads: {},
  generation: 0,
  contextToken: 0,
  lastContext: null,
  lastEditorText: null,

  observeContext(context) {
    set((state) => {
      if (sameObservedContext(state.lastContext, context)) return state;
      return { contextToken: state.contextToken + 1, lastContext: context };
    });
  },

  observeEditorText(text) {
    set((state) => {
      if (state.lastEditorText === text) return state;
      return { contextToken: state.contextToken + 1, lastEditorText: text };
    });
  },

  bumpContextToken() {
    set((state) => ({ contextToken: state.contextToken + 1 }));
  },

  append(key, message) {
    set((state) => {
      const current = state.threads[key] ?? EMPTY_ASSISTANT_BUCKET;
      return {
        threads: {
          ...state.threads,
          [key]: { ...current, messages: [...current.messages, message] },
        },
      };
    });
  },

  setPending(key, pending) {
    set((state) => {
      const current = state.threads[key] ?? EMPTY_ASSISTANT_BUCKET;
      return { threads: { ...state.threads, [key]: { ...current, pending } } };
    });
  },

  setError(key, error) {
    set((state) => {
      const current = state.threads[key] ?? EMPTY_ASSISTANT_BUCKET;
      return { threads: { ...state.threads, [key]: { ...current, error } } };
    });
  },

  updateProposal(key, messageId, updater) {
    set((state) => {
      const current = state.threads[key];
      if (!current) return state;
      return {
        threads: {
          ...state.threads,
          [key]: {
            ...current,
            messages: current.messages.map((message) =>
              message.id === messageId && message.proposal
                ? { ...message, proposal: updater(message.proposal) }
                : message,
            ),
          },
        },
      };
    });
  },

  clearThread(key) {
    set((state) => {
      const current = state.threads[key];
      if (!current) return state;
      return {
        threads: {
          ...state.threads,
          [key]: { ...current, messages: [], error: null },
        },
      };
    });
  },

  clearAll() {
    set((state) => ({
      threads: {},
      generation: state.generation + 1,
      contextToken: state.contextToken + 1,
      lastContext: null,
      lastEditorText: null,
    }));
  },
}));

export function resetAdventureAssistantStore(): void {
  useAdventureAssistantStore.setState({
    threads: {},
    generation: 0,
    contextToken: 0,
    lastContext: null,
    lastEditorText: null,
  });
}
