import type { SchemaIssue } from "../../lib/jsonCheck";
import {
  validateAdventureDocument,
  type AdventureDocumentV2,
  type StoryNodeV2,
} from "./adventureDocument";

export type NodeJsonResult =
  | { node: StoryNodeV2; issues: [] }
  | { node: null; issues: SchemaIssue[] };

export type DocumentJsonResult =
  | { document: AdventureDocumentV2; issues: [] }
  | { document: null; issues: SchemaIssue[] };

export type JsonEditScope = "node" | "document";
export type JsonTextDraft = { base: string; text: string };
export type AdventureJsonDrafts = {
  nodes: Array<JsonTextDraft & { id: string }>;
  document?: JsonTextDraft;
};

export function hasJsonDrafts(drafts: AdventureJsonDrafts): boolean {
  return Boolean(drafts.document || drafts.nodes.length);
}

/** Текст узла для правки: только сам узел, без обёртки хода. */
export function formatNodeJson(node: StoryNodeV2): string {
  return JSON.stringify(node, null, 2);
}

/** Текст всего документа для связанных правок узлов и переходов. */
export function formatDocumentJson(document: AdventureDocumentV2): string {
  return JSON.stringify(document, null, 2);
}

/**
 * Заменяет один узел в документе, сохраняя его ход и порядок среди соседей.
 * Возвращает новый документ; исходный не меняется.
 */
export function replaceNode(
  document: AdventureDocumentV2,
  nodeId: string,
  next: StoryNodeV2,
): AdventureDocumentV2 {
  const turnIndex = document.adventure.turns.findIndex((turn) =>
    turn.nodes.some((node) => node.id === nodeId),
  );
  if (turnIndex < 0) {
    throw new Error(`В документе нет узла «${nodeId}».`);
  }
  return {
    ...document,
    adventure: {
      ...document.adventure,
      turns: document.adventure.turns.map((turn, index) =>
        index === turnIndex
          ? { ...turn, nodes: turn.nodes.map((node) => (node.id === nodeId ? next : node)) }
          : turn,
      ),
    },
  };
}

function issueKey(issue: SchemaIssue): string {
  return `${issue.path}\u0000${issue.message}`;
}

/** Ошибки, которые появились именно из-за правки, а не были в документе раньше. */
export function newIssues(before: SchemaIssue[], after: SchemaIssue[]): SchemaIssue[] {
  const known = new Map<string, number>();
  for (const issue of before) known.set(issueKey(issue), (known.get(issueKey(issue)) ?? 0) + 1);
  return after.filter((issue) => {
    const key = issueKey(issue);
    const count = known.get(key) ?? 0;
    if (count > 0) {
      known.set(key, count - 1);
      return false;
    }
    return true;
  });
}

// JSON.parse validates syntax but retains only the last occurrence of a key.
// Scan strings and container boundaries in the validated source, per object.
function duplicateKey(raw: string): string | undefined {
  const containers: Array<Set<string> | null> = [];
  for (const match of raw.matchAll(/"(?:[^"\\]|\\[\s\S])*"\s*:?|[{}\[\]]/g)) {
    const token = match[0];
    if (token === "{") containers.push(new Set());
    else if (token === "[") containers.push(null);
    else if (token === "}" || token === "]") containers.pop();
    else if (token.endsWith(":")) {
      const keys = containers.at(-1);
      if (!keys) continue;
      const key = JSON.parse(token.slice(0, -1)) as string;
      if (keys.has(key)) return key;
      keys.add(key);
    }
  }
  return undefined;
}

export function parseEditorJson(raw: string): { value: unknown; issues: SchemaIssue[] } {
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return {
      value: null,
      issues: [{ path: "(корень)", message: "Некорректный JSON. Проверьте синтаксис." }],
    };
  }
  const duplicate = duplicateKey(raw);
  if (duplicate !== undefined) {
    return {
      value: null,
      issues: [{ path: "(корень)", message: `Повторяющийся ключ ${JSON.stringify(duplicate)}. Объедините его значения вручную.` }],
    };
  }
  return { value, issues: [] };
}

export type JsonIdReplacementResult =
  | { ok: true; text: string }
  | { ok: false; message: string };

function skipJsonWhitespace(raw: string, start: number): number {
  let index = start;
  while (index < raw.length && /\s/.test(raw[index])) index += 1;
  return index;
}

/** Возвращает индекс сразу после закрывающей кавычки строкового литерала. */
function scanJsonString(raw: string, start: number): number {
  if (raw[start] !== '"') return -1;
  let index = start + 1;
  while (index < raw.length) {
    const char = raw[index];
    if (char === "\\") {
      index += 2;
      continue;
    }
    if (char === '"') return index + 1;
    index += 1;
  }
  return -1;
}

/** Конец значения валидного JSON, начинающегося с позиции start. */
function scanJsonValueEnd(raw: string, start: number): number {
  const first = raw[start];
  if (first === '"') return scanJsonString(raw, start);
  if (first === "{" || first === "[") {
    let depth = 0;
    let index = start;
    while (index < raw.length) {
      const char = raw[index];
      if (char === '"') {
        const end = scanJsonString(raw, index);
        if (end < 0) return -1;
        index = end;
        continue;
      }
      if (char === "{" || char === "[") depth += 1;
      else if (char === "}" || char === "]") {
        depth -= 1;
        if (depth === 0) return index + 1;
      }
      index += 1;
    }
    return -1;
  }
  let index = start;
  while (index < raw.length && !/[\s,}\]]/.test(raw[index])) index += 1;
  return index;
}

/**
 * Меняет только верхнеуровневое поле id в валидном JSON-объекте (или вставляет его),
 * сохраняя остальной текст побайтно. При дубле, неоднозначности или ошибке разбора
 * возвращает отказ и никогда не повреждает исходный текст.
 */
export function replaceTopLevelJsonId(raw: string, nextId: string): JsonIdReplacementResult {
  const parsed = parseEditorJson(raw);
  if (parsed.issues.length) {
    return {
      ok: false,
      message: "Не удалось безопасно изменить id: текст не является корректным JSON без дублей ключей.",
    };
  }
  if (!parsed.value || typeof parsed.value !== "object" || Array.isArray(parsed.value)) {
    return { ok: false, message: "Не удалось безопасно изменить id: нужен JSON-объект." };
  }

  let index = skipJsonWhitespace(raw, 0);
  if (raw[index] !== "{") {
    return { ok: false, message: "Не удалось безопасно изменить id: нужен JSON-объект." };
  }
  const rootOpen = index;
  index += 1;

  let idSpan: { start: number; end: number } | null = null;
  let duplicateTopLevelId = false;
  while (index < raw.length) {
    index = skipJsonWhitespace(raw, index);
    if (raw[index] === "}") break;
    if (raw[index] !== '"') {
      return { ok: false, message: "Не удалось безопасно разобрать верхнеуровневые ключи JSON." };
    }
    const keyEnd = scanJsonString(raw, index);
    if (keyEnd < 0) {
      return { ok: false, message: "Не удалось безопасно разобрать строку ключа JSON." };
    }
    let key: string;
    try {
      key = JSON.parse(raw.slice(index, keyEnd)) as string;
    } catch {
      return { ok: false, message: "Не удалось безопасно разобрать ключ JSON." };
    }
    index = skipJsonWhitespace(raw, keyEnd);
    if (raw[index] !== ":") {
      return { ok: false, message: "Не удалось безопасно разобрать поле JSON." };
    }
    index = skipJsonWhitespace(raw, index + 1);
    const valueStart = index;
    const valueEnd = scanJsonValueEnd(raw, valueStart);
    if (valueEnd <= valueStart) {
      return { ok: false, message: "Не удалось безопасно разобрать значение поля JSON." };
    }
    if (key === "id") {
      if (idSpan) duplicateTopLevelId = true;
      idSpan = { start: valueStart, end: valueEnd };
    }
    index = skipJsonWhitespace(raw, valueEnd);
    if (raw[index] === ",") {
      index += 1;
      continue;
    }
    if (raw[index] === "}") break;
    return { ok: false, message: "Не удалось безопасно разобрать структуру JSON." };
  }

  if (duplicateTopLevelId) {
    return {
      ok: false,
      message: "Не удалось безопасно изменить id: на верхнем уровне несколько полей id.",
    };
  }

  const encoded = JSON.stringify(nextId);
  const nextText = idSpan
    ? `${raw.slice(0, idSpan.start)}${encoded}${raw.slice(idSpan.end)}`
    : (() => {
        const afterOpen = skipJsonWhitespace(raw, rootOpen + 1);
        const empty = raw[afterOpen] === "}";
        const member = `"id": ${encoded}`;
        return `${raw.slice(0, rootOpen + 1)}${empty ? member : `${member},`}${raw.slice(rootOpen + 1)}`;
      })();

  const check = parseJsonObject(nextText);
  if (!check.value || check.value.id !== nextId) {
    return { ok: false, message: "Не удалось безопасно изменить id: проверка результата не прошла." };
  }
  return { ok: true, text: nextText };
}

export function parseJsonObject(raw: string): { value: Record<string, unknown> | null; issues: SchemaIssue[] } {
  const { value, issues } = parseEditorJson(raw);
  if (issues.length) return { value: null, issues };
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return { value: null, issues: [{ path: "(корень)", message: "Нужен JSON-объект." }] };
  }
  return { value: value as Record<string, unknown>, issues: [] };
}

/**
 * Разбирает отредактированный JSON узла и проверяет его в составе документа.
 * Отклоняет смену типа и идентификатора: от них зависят переходы и место в ходе.
 * Связанные правки других узлов делайте в режиме всего документа.
 */
export function parseNodeJson(
  raw: string,
  current: StoryNodeV2,
  document: AdventureDocumentV2,
): NodeJsonResult {
  const parsed = parseJsonObject(raw);
  if (!parsed.value) return { node: null, issues: parsed.issues };
  const candidate = parsed.value;

  if (candidate.kind !== current.kind) {
    return {
      node: null,
      issues: [{ path: "kind", message: `Тип узла нельзя менять: ожидается «${current.kind}».` }],
    };
  }
  if (candidate.id !== current.id) {
    return {
      node: null,
      issues: [{
        path: "id",
        message: `Идентификатор узла нельзя менять: ожидается «${current.id}».`,
      }],
    };
  }

  const before = validateAdventureDocument(document);
  const after = validateAdventureDocument(replaceNode(document, current.id, candidate as StoryNodeV2));
  const issues = newIssues(before, after);
  if (issues.length) return { node: null, issues };

  return { node: candidate as StoryNodeV2, issues: [] };
}

/**
 * Разбирает весь документ целиком: узлы, переходы и маршруты проверяются вместе,
 * поэтому взаимозависимые правки применяются одной операцией.
 */
export function parseDocumentJson(raw: string, document: AdventureDocumentV2): DocumentJsonResult {
  const parsed = parseJsonObject(raw);
  if (!parsed.value) return { document: null, issues: parsed.issues };
  const candidate = parsed.value as unknown as AdventureDocumentV2;

  if (candidate.schema_version !== document.schema_version) {
    return {
      document: null,
      issues: [{
        path: "schema_version",
        message: `Поле schema_version менять нельзя: ожидается ${document.schema_version}.`,
      }],
    };
  }

  const issues = newIssues(validateAdventureDocument(document), validateAdventureDocument(candidate));
  if (issues.length) return { document: null, issues };

  return { document: candidate, issues: [] };
}
