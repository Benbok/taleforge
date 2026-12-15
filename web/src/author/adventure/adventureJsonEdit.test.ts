import { describe, expect, it } from "vitest";

import exampleV2 from "./adventure-v2.example.json";
import {
  validateAdventureDocument,
  type AdventureDocumentV2,
  type ApproachV2,
  type SceneNodeV2,
  type StoryNodeV2,
  type TransitionV2,
} from "./adventureDocument";
import {
  formatDocumentJson,
  formatNodeJson,
  parseDocumentJson,
  parseNodeJson,
  replaceNode,
  replaceTopLevelJsonId,
} from "./adventureJsonEdit";

function sampleDocument(): AdventureDocumentV2 {
  return structuredClone(exampleV2) as AdventureDocumentV2;
}

function sceneById(document: AdventureDocumentV2, nodeId: string): SceneNodeV2 {
  for (const turn of document.adventure.turns) {
    const node = turn.nodes.find((candidate) => candidate.id === nodeId);
    if (node) return node as SceneNodeV2;
  }
  throw new Error(`нет сцены ${nodeId}`);
}

function newApproach(): ApproachV2 {
  return {
    id: "ap_atomic",
    title: "Отказаться от контракта",
    description: "Отряд отказывается идти к башне.",
    location_ids: ["pier"],
    requires: { mode: "all", predicates: [] },
    check: null,
    on_success: [],
    on_failure: [],
  } as ApproachV2;
}

function newTransition(): TransitionV2 {
  return {
    id: "tr_atomic",
    from_node_id: "n1_tower_foot",
    to_node_id: "n2_archive_detour",
    trigger: { kind: "approach", approach_id: "ap_atomic", outcome: "success" },
  } as TransitionV2;
}

describe("правка узла как JSON", () => {
  it("применяет отредактированный узел и возвращает новый узел", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");
    const edited = { ...structuredClone(node), title: "Сцена из JSON", description: "Новое описание" };

    const result = parseNodeJson(JSON.stringify(edited), node, document);

    expect(result.issues).toEqual([]);
    expect(result.node?.title).toBe("Сцена из JSON");
  });

  it("форматирует узел с отступом в два пробела", () => {
    const node = sceneById(sampleDocument(), "n1_tower_foot");

    expect(formatNodeJson(node)).toBe(JSON.stringify(node, null, 2));
  });

  it("отклоняет синтаксическую ошибку с путём (корень)", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");

    const result = parseNodeJson('{"kind": "scene",', node, document);

    expect(result.node).toBeNull();
    expect(result.issues[0]?.path).toBe("(корень)");
    expect(result.issues[0]?.message).toMatch(/Некорректный JSON/);
  });

  it("требует JSON-объект, а не массив", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");

    expect(parseNodeJson("[]", node, document).issues[0]?.message).toMatch(/JSON-объект/);
  });

  it("запрещает менять тип и идентификатор узла", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");

    const changedKind = parseNodeJson(JSON.stringify({ ...node, kind: "ending" }), node, document);
    expect(changedKind.node).toBeNull();
    expect(changedKind.issues[0]?.message).toMatch(/тип узла/i);

    const changedId = parseNodeJson(JSON.stringify({ ...node, id: "other_node" }), node, document);
    expect(changedId.node).toBeNull();
    expect(changedId.issues[0]?.message).toMatch(/идентификатор/i);
  });

  it("показывает новые ошибки схемы и не трогает прежние", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");
    const withoutTitle = { ...structuredClone(node) } as Record<string, unknown>;
    delete withoutTitle.title;

    const result = parseNodeJson(JSON.stringify(withoutTitle), node as StoryNodeV2, document);

    expect(result.node).toBeNull();
    expect(result.issues.length).toBeGreaterThan(0);
    expect(result.issues.every((issue) => issue.path.includes("nodes"))).toBe(true);
  });

  it("сообщает о новых нарушениях ссылок при удалении подхода", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");
    const withoutApproaches = { ...structuredClone(node), approaches: [] };

    const result = parseNodeJson(JSON.stringify(withoutApproaches), node, document);

    expect(result.node).toBeNull();
    expect(result.issues.length).toBeGreaterThan(0);
  });

  it("не даёт добавить подход без перехода в том же узле", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");
    const withExtra = { ...structuredClone(node), approaches: [...node.approaches, newApproach()] };

    const result = parseNodeJson(JSON.stringify(withExtra), node, document);

    expect(result.node).toBeNull();
    expect(result.issues.some((issue) => issue.message.includes("ap_atomic"))).toBe(true);
  });

  it("заменяет узел на том же месте в том же ходу", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");
    const turnIndex = document.adventure.turns.findIndex((turn) =>
      turn.nodes.some((candidate) => candidate.id === node.id),
    );
    const nodeIndex = document.adventure.turns[turnIndex].nodes.findIndex(
      (candidate) => candidate.id === node.id,
    );

    const next = replaceNode(document, node.id, { ...node, title: "Заменённый" });

    expect(next.adventure.turns[turnIndex].nodes[nodeIndex]).toMatchObject({ id: node.id, title: "Заменённый" });
    expect(next.adventure.turns[turnIndex].nodes).toHaveLength(document.adventure.turns[turnIndex].nodes.length);
    expect(document.adventure.turns[turnIndex].nodes[nodeIndex].title).toBe(node.title);
  });

  it("падает с понятной ошибкой, если узла нет в документе", () => {
    const document = sampleDocument();

    expect(() => replaceNode(document, "missing_node", { id: "missing_node" } as StoryNodeV2)).toThrow(
      /missing_node/,
    );
  });
});

describe("безопасная замена id узла в тексте", () => {
  it("меняет только верхнеуровневое поле id, сохраняя вложенные id и форматирование", () => {
    const raw = `{
  "approaches": [ { "id": "ap_check", "title": "Проверка" } ],
  "kind" :  "scene",
  "id"   : "turn_01_corvus_terms",
  "title":"Сцена 1"
}`;

    const result = replaceTopLevelJsonId(raw, "n1");

    expect(result.ok).toBe(true);
    if (result.ok) {
      expect(result.text).toBe(raw.replace('"turn_01_corvus_terms"', '"n1"'));
      expect(JSON.parse(result.text)).toMatchObject({
        id: "n1",
        approaches: [{ id: "ap_check" }],
      });
    }
  });

  it("безопасно вставляет отсутствующее верхнеуровневое id", () => {
    const raw = `{
  "kind": "scene",
  "approaches": [{ "id": "ap_check" }]
}`;

    const result = replaceTopLevelJsonId(raw, "n1");

    expect(result.ok).toBe(true);
    if (result.ok) {
      expect(result.text).toBe(`{"id": "n1",${raw.slice(1)}`);
      expect(JSON.parse(result.text)).toMatchObject({
        id: "n1",
        kind: "scene",
        approaches: [{ id: "ap_check" }],
      });
    }
  });

  it("отказывается менять текст при дубле id, синтаксической ошибке и не-объекте", () => {
    const duplicate = replaceTopLevelJsonId('{"id":"a","id":"b","kind":"scene"}', "n1");
    expect(duplicate.ok).toBe(false);
    if (!duplicate.ok) expect(duplicate.message).toMatch(/id|повтор/i);

    expect(replaceTopLevelJsonId('{"id":"a",', "n1").ok).toBe(false);
    expect(replaceTopLevelJsonId("[]", "n1").ok).toBe(false);
  });
});

describe("правка всего документа как JSON", () => {
  it("применяет связанные правки узла и переходов за одну операцию", () => {
    const document = sampleDocument();
    const node = sceneById(document, "n1_tower_foot");

    // По отдельности такой шаг невозможен: подход ссылается на ещё не созданный переход.
    const nodeOnly = parseNodeJson(
      JSON.stringify({ ...node, approaches: [...node.approaches, newApproach()] }),
      node,
      document,
    );
    expect(nodeOnly.node).toBeNull();

    const together = structuredClone(document);
    const target = sceneById(together, "n1_tower_foot");
    target.approaches.push(newApproach());
    together.adventure.transitions.push(newTransition());

    const result = parseDocumentJson(JSON.stringify(together), document);

    expect(result.issues).toEqual([]);
    expect(result.document?.adventure.transitions.some((tr) => tr.id === "tr_atomic")).toBe(true);
    const applied = sceneById(result.document!, "n1_tower_foot");
    expect(applied.approaches.some((approach) => approach.id === "ap_atomic")).toBe(true);
    expect(validateAdventureDocument(result.document)).toEqual([]);
  });

  it("форматирует документ целиком", () => {
    const document = sampleDocument();

    expect(formatDocumentJson(document)).toBe(JSON.stringify(document, null, 2));
  });

  it("отклоняет битый JSON и не объект", () => {
    const document = sampleDocument();

    expect(parseDocumentJson("{", document).issues[0]?.message).toMatch(/Некорректный JSON/);
    expect(parseDocumentJson("[]", document).issues[0]?.message).toMatch(/JSON-объект/);
  });

  it("отклоняет повторный ключ transitions, в том числе с JSON-экранированием", () => {
    const document = sampleDocument();
    const raw = JSON.stringify(document).replace('"transitions":', '"transiti\\u006fns":[],"transitions":');
    const result = parseDocumentJson(raw, document);
    expect(result.document).toBeNull();
    expect(result.issues[0]?.message).toMatch(/повтор.*transitions/i);
  });

  it("не даёт сменить версию схемы", () => {
    const document = sampleDocument();
    const result = parseDocumentJson(JSON.stringify({ ...document, schema_version: 1 }), document);

    expect(result.document).toBeNull();
    expect(result.issues[0]?.message).toMatch(/schema_version/);
  });

  it("отклоняет новые нарушения ссылок с точным путём", () => {
    const document = sampleDocument();
    const broken = structuredClone(document);
    broken.adventure.transitions[0].to_node_id = "no_such_node";

    const result = parseDocumentJson(JSON.stringify(broken), document);

    expect(result.document).toBeNull();
    expect(result.issues.length).toBeGreaterThan(0);
    expect(result.issues.some((issue) => issue.path.includes("transitions[0]"))).toBe(true);
  });

  it("не трогает уже существующие нарушения документа", () => {
    const document = sampleDocument();
    const known = structuredClone(document);
    known.adventure.transitions[0].to_node_id = "no_such_node";
    expect(validateAdventureDocument(known).length).toBeGreaterThan(0);

    // Правка заголовка не должна блокироваться прежней поломкой.
    const edited = { ...structuredClone(known), world: { ...known.world, title: "Новый мир" } };
    const result = parseDocumentJson(JSON.stringify(edited), known as AdventureDocumentV2);

    expect(result.issues).toEqual([]);
    expect(result.document?.world.title).toBe("Новый мир");
  });
});
