import { create } from "zustand";
import type { AdventureDocument } from "../author/adventure/adventureDocument";

const STORAGE_KEY = "taleforge:adventure-preview";

function makeLocalId(): string {
  const c = globalThis.crypto;
  return c && "randomUUID" in c ? c.randomUUID() : `local-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

type PreviewPayload = {
  document: AdventureDocument | null;
  raw: string;
  source: string;
  draft: { id: string; revision: number } | null;
  stored: AdventureDocument | null;
  localDraftId?: string | null;
};

type AdventurePreviewState = Omit<PreviewPayload, "localDraftId"> & {
  localDraftId: string | null;
  open: (payload: PreviewPayload) => void;
  setDocument: (document: AdventureDocument, raw?: string) => void;
  setSaved: (draft: { id: string; revision: number }, document: AdventureDocument) => void;
  resetToStored: () => void;
  clear: () => void;
};

function persistSnapshot(payload: PreviewPayload & { localDraftId: string | null }) {
  try {
    if (!payload.document) {
      sessionStorage.removeItem(STORAGE_KEY);
      return;
    }
    sessionStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        document: payload.document,
        raw: payload.raw,
        source: payload.source,
        draft: payload.draft,
        localDraftId: payload.localDraftId,
      }),
    );
  } catch {
    // Ignore unavailable or full sessionStorage
  }
}

function loadInitialSnapshot(): PreviewPayload & { localDraftId: string | null } {
  try {
    const rawJson = sessionStorage.getItem(STORAGE_KEY);
    if (!rawJson) {
      return { document: null, raw: "", source: "", draft: null, stored: null, localDraftId: null };
    }
    const parsed = JSON.parse(rawJson) as Partial<PreviewPayload>;
    if (parsed && parsed.document && typeof parsed.document === "object") {
      return {
        document: parsed.document,
        raw: typeof parsed.raw === "string" ? parsed.raw : JSON.stringify(parsed.document, null, 2),
        source: typeof parsed.source === "string" ? parsed.source : "",
        draft: parsed.draft ?? null,
        stored: parsed.draft ? parsed.document : null,
        localDraftId: parsed.draft?.id ?? (typeof parsed.localDraftId === "string" ? parsed.localDraftId : makeLocalId()),
      };
    }
  } catch {
    // Ignore corrupted snapshot
  }
  return { document: null, raw: "", source: "", draft: null, stored: null, localDraftId: null };
}

export const useAdventurePreview = create<AdventurePreviewState>((set, get) => ({
  ...loadInitialSnapshot(),

  open(payload) {
    const localDraftId = payload.draft?.id ?? payload.localDraftId ?? makeLocalId();
    const next = { ...payload, localDraftId };
    persistSnapshot(next);
    set(next);
  },

  setDocument(document, raw) {
    const nextRaw = raw ?? JSON.stringify(document, null, 2);
    const localDraftId = get().draft?.id ?? get().localDraftId ?? makeLocalId();
    const next = {
      document,
      raw: nextRaw,
      source: get().source,
      draft: get().draft,
      stored: get().stored,
      localDraftId,
    };
    persistSnapshot(next);
    set({ document, raw: nextRaw, localDraftId });
  },

  setSaved(draft, document) {
    const nextRaw = JSON.stringify(document, null, 2);
    const next = {
      document,
      raw: nextRaw,
      source: get().source,
      draft,
      stored: document,
      localDraftId: draft.id,
    };
    persistSnapshot(next);
    set({ draft, stored: document, document, raw: nextRaw, localDraftId: draft.id });
  },

  resetToStored() {
    const { stored, source, draft, localDraftId } = get();
    if (!stored) return;
    const raw = JSON.stringify(stored, null, 2);
    const next = { document: stored, raw, source, draft, stored, localDraftId: draft?.id ?? localDraftId };
    persistSnapshot(next);
    set({ document: stored, raw });
  },

  clear() {
    const empty = { document: null, raw: "", source: "", draft: null, stored: null, localDraftId: null };
    persistSnapshot(empty);
    set(empty);
  },
}));
