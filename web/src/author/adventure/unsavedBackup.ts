import type { AdventureDocument } from "./adventureDocument";
import type { AdventureJsonDrafts, JsonTextDraft } from "./adventureJsonEdit";
import type { ManualAnswer, ManualAnswers } from "./graphEditDecisions";

export type GraphEditBackupEntry = {
  nodeId: string;
  text: string;
  answers: ManualAnswers;
};

/**
 * Unsaved author edits live only in React state, so a refresh, a closed tab or
 * an in-app navigation silently threw them away. A per-project sessionStorage
 * backup lets the editor offer them back on the next open.
 */
export type UnsavedBackup = {
  projectId: string;
  /** revision the edits were based on */
  baseRevision: number;
  savedAt: string;
  document: AdventureDocument;
  jsonDrafts?: AdventureJsonDrafts;
  graphEdits?: GraphEditBackupEntry[];
};

export type WriteUnsavedBackupResult =
  | { ok: true }
  | { ok: false; reason: "unavailable" | "quota" | "error"; message: string };

const KEY_PREFIX = "taleforge:author-unsaved:";
const FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);
const OPTIONAL_ANSWER_STRING_FIELDS = [
  "transitionId",
  "approachId",
  "outcome",
  "targetNodeId",
  "newEndingId",
  "newEndingTitle",
  "newEndingDescription",
  "newEndingBranchId",
  "allowAddEffectApproachId",
  "allowAddEffectOutcome",
  "allowAddEffectSnapshot",
  "allowAddEffectText",
] as const;

function storage(): Storage | null {
  try {
    return globalThis.sessionStorage ?? null;
  } catch {
    return null;
  }
}

export function unsavedBackupKey(projectId: string): string {
  return `${KEY_PREFIX}${projectId}`;
}

/**
 * Копия текущей сессии. Пишется рядом с сохранённой копией, которую автор ещё
 * не решился восстановить или отклонить, чтобы первая же новая правка не затирала её.
 */
export function unsavedSessionBackupKey(projectId: string, sessionId: string): string {
  return `${KEY_PREFIX}session:${projectId}:${sessionId}`;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function isTextDraft(value: unknown): value is JsonTextDraft {
  if (!isPlainObject(value)) return false;
  return typeof value.base === "string" && typeof value.text === "string";
}

function isJsonDrafts(value: unknown): value is AdventureJsonDrafts {
  if (!isPlainObject(value)) return false;
  const drafts = value as Partial<AdventureJsonDrafts>;
  return Boolean(
    Array.isArray(drafts.nodes)
    && drafts.nodes.every((node) => isTextDraft(node) && typeof (node as { id?: unknown }).id === "string")
    && (drafts.document === undefined || isTextDraft(drafts.document)),
  );
}

function sanitizeManualAnswer(value: unknown): ManualAnswer | null {
  if (!isPlainObject(value)) return null;
  const answer: ManualAnswer = {};
  if (value.mode !== undefined) {
    if (value.mode !== "rebind" && value.mode !== "remove") return null;
    answer.mode = value.mode;
  }
  if (value.targetMode !== undefined) {
    if (value.targetMode !== "existing" && value.targetMode !== "new_ending") return null;
    answer.targetMode = value.targetMode;
  }
  if (value.allowAddEffect !== undefined) {
    if (typeof value.allowAddEffect !== "boolean") return null;
    answer.allowAddEffect = value.allowAddEffect;
  }
  for (const field of OPTIONAL_ANSWER_STRING_FIELDS) {
    if (value[field] !== undefined) {
      if (typeof value[field] !== "string") return null;
      answer[field] = value[field];
    }
  }
  return answer;
}

function sanitizeManualAnswers(value: unknown): ManualAnswers | null {
  if (!isPlainObject(value)) return null;
  const result: ManualAnswers = {};
  for (const [key, rawAnswer] of Object.entries(value)) {
    if (!key || FORBIDDEN_KEYS.has(key)) continue;
    const cleaned = sanitizeManualAnswer(rawAnswer);
    if (!cleaned) continue;
    result[key] = cleaned;
  }
  return result;
}

function sanitizeGraphEdits(value: unknown): GraphEditBackupEntry[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const entries: GraphEditBackupEntry[] = [];
  for (const item of value) {
    if (!isPlainObject(item)) continue;
    if (typeof item.nodeId !== "string" || !item.nodeId) continue;
    if (typeof item.text !== "string") continue;
    const answers = sanitizeManualAnswers(item.answers);
    if (!answers) continue;
    entries.push({ nodeId: item.nodeId, text: item.text, answers });
  }
  return entries;
}

function isQuotaError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const name = "name" in err ? String((err as { name?: unknown }).name) : "";
  const message = "message" in err ? String((err as { message?: unknown }).message) : "";
  return (
    name === "QuotaExceededError" ||
    name === "NS_ERROR_DOM_QUOTA_REACHED" ||
    /quota/i.test(message)
  );
}

function parseStoredBackup(raw: string | null, projectId: string): UnsavedBackup | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!isPlainObject(parsed)) return null;
    if (
      parsed.projectId !== projectId ||
      typeof parsed.baseRevision !== "number" ||
      !Number.isFinite(parsed.baseRevision) ||
      typeof parsed.savedAt !== "string" ||
      !parsed.savedAt ||
      !isPlainObject(parsed.document) ||
      (parsed.jsonDrafts !== undefined && !isJsonDrafts(parsed.jsonDrafts))
    ) {
      return null;
    }
    let graphEdits: GraphEditBackupEntry[] | undefined;
    if (parsed.graphEdits !== undefined) {
      graphEdits = sanitizeGraphEdits(parsed.graphEdits);
      if (graphEdits === undefined) return null;
    }
    const cleanJsonDrafts: AdventureJsonDrafts | undefined = parsed.jsonDrafts
      ? {
          nodes: parsed.jsonDrafts.nodes.map((node) => ({
            id: node.id,
            base: node.base,
            text: node.text,
          })),
          ...(parsed.jsonDrafts.document
            ? { document: { base: parsed.jsonDrafts.document.base, text: parsed.jsonDrafts.document.text } }
            : {}),
        }
      : undefined;
    return {
      projectId: parsed.projectId,
      baseRevision: parsed.baseRevision,
      savedAt: parsed.savedAt,
      document: parsed.document as AdventureDocument,
      ...(cleanJsonDrafts ? { jsonDrafts: cleanJsonDrafts } : {}),
      ...(graphEdits && graphEdits.length > 0 ? { graphEdits } : {}),
    };
  } catch {
    return null;
  }
}

export function readUnsavedBackupAt(key: string, projectId: string): UnsavedBackup | null {
  const store = storage();
  if (!store) return null;
  try {
    return parseStoredBackup(store.getItem(key), projectId);
  } catch {
    return null;
  }
}

export function readUnsavedBackup(projectId: string): UnsavedBackup | null {
  return readUnsavedBackupAt(unsavedBackupKey(projectId), projectId);
}

/** Все копии проекта: основная и копии незавершённых сессий. Новые — первыми. */
export function listUnsavedBackups(projectId: string): Array<{ key: string; backup: UnsavedBackup }> {
  const store = storage();
  if (!store) return [];
  const found: Array<{ key: string; backup: UnsavedBackup }> = [];
  const read = (key: string) => {
    const backup = readUnsavedBackupAt(key, projectId);
    if (backup) found.push({ key, backup });
  };
  read(unsavedBackupKey(projectId));
  const prefix = `${KEY_PREFIX}session:${projectId}:`;
  try {
    const keys: string[] = [];
    for (let index = 0; index < store.length; index += 1) {
      const key = store.key(index);
      if (key && key.startsWith(prefix)) keys.push(key);
    }
    for (const key of keys) read(key);
  } catch {
    // ignore unreadable storage
  }
  found.sort((left, right) => {
    if (left.backup.savedAt === right.backup.savedAt) return right.key.localeCompare(left.key);
    return right.backup.savedAt.localeCompare(left.backup.savedAt);
  });
  return found;
}

export function writeUnsavedBackupAt(
  key: string,
  projectId: string,
  payload: {
    baseRevision: number;
    document: AdventureDocument;
    jsonDrafts?: AdventureJsonDrafts;
    graphEdits?: GraphEditBackupEntry[];
    savedAt?: Date;
  },
): WriteUnsavedBackupResult {
  const store = storage();
  if (!store) {
    return {
      ok: false,
      reason: "unavailable",
      message:
        "Локальное резервное копирование недоступно (sessionStorage отключён или недоступен). Скопируйте текст перед закрытием вкладки.",
    };
  }
  try {
    const cleanGraphEdits = payload.graphEdits && payload.graphEdits.length > 0
      ? payload.graphEdits.map((entry) => ({
          nodeId: entry.nodeId,
          text: entry.text,
          answers: entry.answers,
        }))
      : undefined;
    const cleanPayload: UnsavedBackup = {
      projectId,
      baseRevision: payload.baseRevision,
      savedAt: (payload.savedAt ?? new Date()).toISOString(),
      document: payload.document,
      ...(payload.jsonDrafts ? { jsonDrafts: payload.jsonDrafts } : {}),
      ...(cleanGraphEdits ? { graphEdits: cleanGraphEdits } : {}),
    };
    store.setItem(key, JSON.stringify(cleanPayload));
    return { ok: true };
  } catch (err) {
    if (isQuotaError(err)) {
      return {
        ok: false,
        reason: "quota",
        message:
          "Не удалось сохранить локальную резервную копию: недостаточно места в sessionStorage. Скопируйте текст перед закрытием вкладки.",
      };
    }
    return {
      ok: false,
      reason: "error",
      message:
        "Не удалось сохранить локальную резервную копию в sessionStorage. Скопируйте текст перед закрытием вкладки.",
    };
  }
}

export function writeUnsavedBackup(
  projectId: string,
  payload: {
    baseRevision: number;
    document: AdventureDocument;
    jsonDrafts?: AdventureJsonDrafts;
    graphEdits?: GraphEditBackupEntry[];
    savedAt?: Date;
  },
): WriteUnsavedBackupResult {
  return writeUnsavedBackupAt(unsavedBackupKey(projectId), projectId, payload);
}

export function clearUnsavedBackupAt(key: string): void {
  const store = storage();
  if (!store) return;
  try {
    store.removeItem(key);
  } catch {
    // ignore
  }
}

export function clearUnsavedBackup(projectId: string): void {
  clearUnsavedBackupAt(unsavedBackupKey(projectId));
}

export function sameDocument(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
