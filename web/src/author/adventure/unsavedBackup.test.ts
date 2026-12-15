import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import exampleV2 from "./adventure-v2.example.json";
import type { AdventureDocument } from "./adventureDocument";
import {
  clearUnsavedBackup,
  readUnsavedBackup,
  unsavedBackupKey,
  writeUnsavedBackup,
} from "./unsavedBackup";

const baseDoc = exampleV2 as unknown as AdventureDocument;

describe("unsavedBackup fail-closed validation and graphEdits", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    sessionStorage.clear();
  });

  it("persists and reads graphEdits per project and strips unknown fields", () => {
    const result = writeUnsavedBackup("p1", {
      baseRevision: 3,
      document: baseDoc,
      jsonDrafts: { nodes: [{ id: "n1", base: "{}", text: '{"id":"n1"}' }] },
      graphEdits: [
        {
          nodeId: "n1",
          text: '{"id":"n1"}',
          answers: { "scene:n1:approach:ap_new:success": { targetMode: "existing", targetNodeId: "n2_end_b" } },
        },
      ],
    });
    expect(result).toEqual({ ok: true });

    // Inject forbidden ready/preview fields into stored JSON; readUnsavedBackup must strip them.
    const raw = JSON.parse(sessionStorage.getItem(unsavedBackupKey("p1"))!);
    raw.analysis = { status: "ready" };
    raw.preview = { author: [] };
    raw.candidate_document = baseDoc;
    sessionStorage.setItem(unsavedBackupKey("p1"), JSON.stringify(raw));

    const loaded = readUnsavedBackup("p1");
    expect(loaded).not.toBeNull();
    expect(loaded?.graphEdits).toEqual([
      {
        nodeId: "n1",
        text: '{"id":"n1"}',
        answers: { "scene:n1:approach:ap_new:success": { targetMode: "existing", targetNodeId: "n2_end_b" } },
      },
    ]);
    expect(loaded).not.toHaveProperty("analysis");
    expect(loaded).not.toHaveProperty("preview");
    expect(loaded).not.toHaveProperty("candidate_document");
    expect(readUnsavedBackup("p2")).toBeNull();
    clearUnsavedBackup("p1");
  });

  it("fails closed on malformed backup payloads and ignores malformed graphEdits entries", () => {
    sessionStorage.setItem(unsavedBackupKey("p1"), JSON.stringify({
      projectId: "p1",
      baseRevision: Number.NaN,
      savedAt: new Date().toISOString(),
      document: baseDoc,
    }));
    expect(readUnsavedBackup("p1")).toBeNull();

    sessionStorage.setItem(unsavedBackupKey("p1"), JSON.stringify({
      projectId: "p1",
      baseRevision: 1,
      savedAt: new Date().toISOString(),
      document: baseDoc,
      graphEdits: "not-an-array",
    }));
    expect(readUnsavedBackup("p1")).toBeNull();

    // Array with valid + malformed entries: keep valid, ignore malformed
    sessionStorage.setItem(unsavedBackupKey("p1"), '{"projectId":"p1","baseRevision":1,"savedAt":"2026-12-14T00:00:00.000Z","document":' +
      JSON.stringify(baseDoc) +
      ',"graphEdits":[{"nodeId":"","text":"x","answers":{}},{"nodeId":"n1","text":123,"answers":{}},{"nodeId":"n1","text":"{\\"id\\":\\"n1\\"}","answers":{"__proto__":{"targetNodeId":"bad"},"k_bad":123,"k_ok":{"targetMode":"existing","targetNodeId":"n2_end_b"}}},{"nodeId":"n2","text":"{}","answers":null}]}');

    const loaded = readUnsavedBackup("p1");
    expect(loaded).not.toBeNull();
    expect(loaded?.graphEdits).toEqual([
      {
        nodeId: "n1",
        text: '{"id":"n1"}',
        answers: { k_ok: { targetMode: "existing", targetNodeId: "n2_end_b" } },
      },
    ]);
  });

  it("reports quota/unavailable errors instead of silently pretending backup succeeded", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Quota exceeded", "QuotaExceededError");
    });
    const quota = writeUnsavedBackup("p1", { baseRevision: 1, document: baseDoc });
    expect(quota.ok).toBe(false);
    if (!quota.ok) {
      expect(quota.reason).toBe("quota");
      expect(quota.message).toMatch(/sessionStorage|копируйте/i);
    }

    vi.stubGlobal("sessionStorage", undefined);
    const unavailable = writeUnsavedBackup("p1", { baseRevision: 1, document: baseDoc });
    expect(unavailable.ok).toBe(false);
    if (!unavailable.ok) {
      expect(unavailable.reason).toBe("unavailable");
      expect(unavailable.message).toMatch(/sessionStorage|недоступ/i);
    }
  });
});
