import { create } from "zustand";
import type { AdventureDocument } from "../author/adventure/adventureDocument";

const STORAGE_KEY = "taleforge:adventure-preview";

type PreviewPayload = {
  document: AdventureDocument | null;
  raw: string;
  source: string;
  draft: { id: string; revision: number } | null;
  stored: AdventureDocument | null;
};

type AdventurePreviewState = PreviewPayload & {
  open: (payload: PreviewPayload) => void;
  setDocument: (document: AdventureDocument, raw?: string) => void;
  setSaved: (draft: { id: string; revision: number }, document: AdventureDocument) => void;
  resetToStored: () => void;
  clear: () => void;
};

function persistSnapshot(payload: PreviewPayload) {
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
      }),
    );
  } catch {
    // Ignore unavailable or full sessionStorage
  }
}

function loadInitialSnapshot(): PreviewPayload {
  try {
    const rawJson = sessionStorage.getItem(STORAGE_KEY);
    if (!rawJson) {
      return { document: null, raw: "", source: "", draft: null, stored: null };
    }
    const parsed = JSON.parse(rawJson) as Partial<PreviewPayload>;
    if (parsed && parsed.document && typeof parsed.document === "object") {
      return {
        document: parsed.document,
        raw: typeof parsed.raw === "string" ? parsed.raw : JSON.stringify(parsed.document, null, 2),
        source: typeof parsed.source === "string" ? parsed.source : "",
        draft: parsed.draft ?? null,
        stored: parsed.draft ? parsed.document : null,
      };
    }
  } catch {
    // Ignore corrupted snapshot
  }
  return { document: null, raw: "", source: "", draft: null, stored: null };
}

export const useAdventurePreview = create<AdventurePreviewState>((set, get) => ({
  ...loadInitialSnapshot(),

  open(payload) {
    persistSnapshot(payload);
    set(payload);
  },

  setDocument(document, raw) {
    const nextRaw = raw ?? JSON.stringify(document, null, 2);
    const next: PreviewPayload = {
      document,
      raw: nextRaw,
      source: get().source,
      draft: get().draft,
      stored: get().stored,
    };
    persistSnapshot(next);
    set({ document, raw: nextRaw });
  },

  setSaved(draft, document) {
    const nextRaw = JSON.stringify(document, null, 2);
    const next: PreviewPayload = {
      document,
      raw: nextRaw,
      source: get().source,
      draft,
      stored: document,
    };
    persistSnapshot(next);
    set({ draft, stored: document, document, raw: nextRaw });
  },

  resetToStored() {
    const { stored, source, draft } = get();
    if (!stored) return;
    const raw = JSON.stringify(stored, null, 2);
    const next: PreviewPayload = { document: stored, raw, source, draft, stored };
    persistSnapshot(next);
    set({ document: stored, raw });
  },

  clear() {
    const empty: PreviewPayload = { document: null, raw: "", source: "", draft: null, stored: null };
    persistSnapshot(empty);
    set(empty);
  },
}));
