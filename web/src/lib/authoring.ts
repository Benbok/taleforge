// Клиент пространства автора. Только REST и собственные ключи запросов: игровой сокет и stores сюда не входят.
import { api } from "./api";
import type { AuthorProjectRename, ProjectDetail, ProjectSummary, ProjectView } from "./api.gen";

export type AdventureAssistantSource =
  | { kind: "preview"; document: Record<string, unknown> }
  | { kind: "draft"; draft_id: string; base_revision: number; document?: Record<string, unknown> | null }
  | { kind: "project"; project_id: string; base_revision: number; document?: Record<string, unknown> | null };

export type AdventureAssistantHistoryEntry = {
  role: "user" | "assistant";
  content: string;
  node_id?: string | null;
};

export type AdventureNodeFieldChange = {
  field: "title" | "description" | "objective" | "npc_line";
  npc_id: string | null;
  npc_title: string | null;
  line_index: number | null;
  before: string;
  after: string;
};

export type AdventureNodeProposal = {
  node_id: string;
  base_revision: number;
  changes: AdventureNodeFieldChange[];
};

export type AdventureAssistantReply = {
  message: string;
  node_id: string;
  base_revision: number;
  proposal: AdventureNodeProposal | null;
};

export type AdventureAssistantRequest = {
  source: AdventureAssistantSource;
  node_id: string;
  message: string;
  history: AdventureAssistantHistoryEntry[];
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
  askAdventureAssistant: (body: AdventureAssistantRequest) =>
    api<AdventureAssistantReply>("/api/author/adventure-assistant/messages", { body }),
};
