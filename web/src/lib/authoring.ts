// Клиент пространства автора. Только REST и собственные ключи запросов: игровой сокет и stores сюда не входят.
import { api } from "./api";
import type {
  AdventureDocumentProposal,
  AdventureProposalIssue,
  AdventureProposalReply,
  AdventureProposalRequest,
  AssistantHistoryEntry,
  AuthorProjectRename,
  GraphEditContext,
  GraphEditDelta,
  GraphEditManualContext,
  GraphEditReply,
  ProjectDetail,
  ProjectLaunchSettings,
  ProjectSummary,
  ProjectView,
  ProposalWorkspace,
} from "./api.gen";

export type {
  AdventureDocumentProposal,
  AdventureProposalIssue,
  AdventureProposalReply,
  AdventureProposalRequest,
  AssistantHistoryEntry,
  GraphEditDelta,
  ProjectLaunchSettings,
  ProposalWorkspace,
};

export type AdventureAssistantSource =
  | { kind: "preview"; document: Record<string, unknown> }
  | { kind: "draft"; draft_id: string; base_revision: number; document?: Record<string, unknown> | null }
  | { kind: "project"; project_id: string; base_revision: number; document?: Record<string, unknown> | null };

export type AdventureAssistantHistoryEntry = {
  role: "user" | "assistant";
  content: string;
  node_id?: string | null;
};

export type AdventureAssistantReply = {
  message: string;
  node_id: string;
  base_revision: number;
  graph_edit: GraphEditReply;
};

export type AdventureAssistantRequest = {
  source: AdventureAssistantSource;
  node_id: string;
  message: string;
  history: AdventureAssistantHistoryEntry[];
  graph_edit: GraphEditContext | GraphEditManualContext;
};

export type View = "summary" | "full";

export const authorKeys = {
  projects: ["author", "projects"] as const,
  project: (id: string, view: View) => ["author", id, "project", view] as const,
};

/** Ключ идемпотентности: один на намерение, а не на нажатие, поэтому двойной клик не создаёт дубль. */
export function newRequestKey(): string {
  const c = globalThis.crypto;
  return c && "randomUUID" in c ? c.randomUUID() : `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

const base = (id: string) => `/api/author/projects/${id}`;

export const authoring = {
  setCatalog: (id: string, listed: boolean) => api<ProjectDetail>(`${base(id)}/catalog`, { method: "PUT", body: { listed } }),
  archiveProject: (id: string) => api<void>(`${base(id)}/archive`, { method: "POST" }),
  listProjects: () => api<ProjectSummary[]>("/api/author/projects"),
  renameProject: (id: string, body: AuthorProjectRename) => api<ProjectDetail>(base(id), { method: "PATCH", body }),
  getProject: (id: string, view: View) => api<ProjectView>(`${base(id)}?view=${view}`),
  getProjectLaunchSettings: (id: string) =>
    api<ProjectLaunchSettings>(`${base(id)}/launch-settings`),
  updateProjectLaunchSettings: (id: string, body: ProjectLaunchSettings) =>
    api<ProjectLaunchSettings>(`${base(id)}/launch-settings`, { method: "PUT", body }),
  askAdventureAssistant: (body: AdventureAssistantRequest) =>
    api<AdventureAssistantReply>("/api/author/adventure-assistant/messages", { body }),
  proposeAdventureEdit: (body: AdventureProposalRequest) =>
    api<AdventureProposalReply>("/api/author/adventure-assistant/proposals", { body }),
};
