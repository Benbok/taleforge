import type { AdventureAssistantSource } from "../../lib/authoring";
import type { AdventureDocumentV2 } from "./adventureDocument";

export type AssistantSourceRef =
  | { kind: "preview" }
  | { kind: "draft"; draftId: string; baseRevision: number }
  | { kind: "project"; projectId: string; baseRevision: number };

export function assistantSourceKey(source: AssistantSourceRef): string {
  return JSON.stringify(source);
}

export function buildApiSource(
  source: AssistantSourceRef,
  document: AdventureDocumentV2,
): AdventureAssistantSource {
  const snapshot = document as unknown as Record<string, unknown>;
  if (source.kind === "preview") return { kind: "preview", document: snapshot };
  if (source.kind === "draft") {
    return {
      kind: "draft",
      draft_id: source.draftId,
      base_revision: source.baseRevision,
      document: snapshot,
    };
  }
  return {
    kind: "project",
    project_id: source.projectId,
    base_revision: source.baseRevision,
    document: snapshot,
  };
}

export function expectedBaseRevision(source: AssistantSourceRef): number {
  return source.kind === "preview" ? 0 : source.baseRevision;
}
