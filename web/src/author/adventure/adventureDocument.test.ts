import { expect, it } from "vitest";
import { readAdventure, validateAdventureStructure, type AdventureDocumentV2 } from "./adventureDocument";
import exampleV2 from "./adventure-v2.example.json";

function technicalV2(): AdventureDocumentV2 {
  return {
    schema_version: 2,
    world: {
      title: "Технический полигон",
      description: "Компактный граф",
      rules: [],
      locations: [{ id: "loc_a", title: "Узел А", description: "Первая точка", features: [] }],
      passages: [],
      factions: [],
      npcs: [{ id: "npc_1", title: "НПС-1", description: "Свидетель", location_id: "loc_a", role: "Связной", motives: [], attitude: 0, known_fact_ids: [] }],
      objects: [],
      items: [{ id: "item_1", title: "Жетон", description: "Пропуск", location_id: "loc_a", hidden: false }],
    },
    adventure: {
      title: "Технический сценарий",
      premise: "Проверка графа v2.",
      hero_requirements: [],
      pregenerated_heroes: [],
      main_quest_id: "q_main",
      quests: [{ id: "q_main", title: "Квест", description: "Дойти до финала.", task_ids: ["t_1"] }],
      tasks: [{
        id: "t_1", title: "Задача", description: "Открыть путь.", stakes: "Время.",
        completion: { mode: "all", predicates: [{ kind: "party_has_item", target_id: "item_1" }] },
        routes: [{ id: "r_1", title: "Маршрут", description: "Через сцену.", steps: [{ node_id: "n1", approach_id: "ap_check" }] }],
      }],
      facts: [{ id: "f_1", title: "Факт", description: "Секрет", visibility: "author" }],
      clues: [{ id: "c_1", title: "Улика", description: "Зацепка", fact_id: "f_1", sources: [{ node_id: "n1", approach_id: "ap_check" }] }],
      initial_state: { node_id: "n0", location_id: "loc_a", existing_fact_ids: ["f_1"], revealed_clue_ids: [], party_item_ids: [] },
      branches: [{ id: "br_a", title: "Ветка А" }, { id: "br_b", title: "Ветка Б" }],
      turns: [
        {
          number: 0,
          nodes: [{
            id: "n0", kind: "opening", title: "Старт", description: "Завязка",
            hook: "Повод", team_prompt: "Назовите отряд", guide_npc_id: "npc_1",
            shared: true, location_ids: ["loc_a"], npc_ids: ["npc_1"],
            npc_lines: [{ npc_id: "npc_1", text: "Начинайте." }],
          }],
        },
        {
          number: 1,
          nodes: [{
            id: "n1", kind: "scene", title: "Сцена 1", description: "Описание 1",
            branch_id: "br_a", location_ids: ["loc_a"], npc_ids: ["npc_1"],
            npc_lines: [{ npc_id: "npc_1", text: "Реплика 1" }],
            clue_ids: ["c_1"], object_ids: [], objective: "Проверить дверь",
            approaches: [{
              id: "ap_check", title: "Проверка", description: "Бросок",
              location_ids: ["loc_a"], requires: { mode: "all", predicates: [] },
              check: { trait: "int", difficulty: 11 },
              on_success: [{ kind: "reveal_clue", target_id: "c_1" }, { kind: "give_item", target_id: "item_1" }],
              on_failure: [{ kind: "change_npc_attitude", target_id: "npc_1", delta: -1 }],
            }],
            fallback: {
              description: "Импровизация", check: { trait: "dex", difficulty: 13 },
              on_success: [{ kind: "give_item", target_id: "item_1" }], on_failure: [],
            },
            unmatched: { description: "Не подходит", on_failure: [] },
          }],
        },
        {
          number: 2,
          nodes: [
            { id: "n2_end", kind: "ending", title: "Быстрый финал", description: "Конец 2", branch_id: "br_a" },
            {
              id: "n2_retry", kind: "scene", title: "Сцена 2 (ветка Б)", description: "Повтор",
              branch_id: "br_b", location_ids: ["loc_a"], npc_ids: ["npc_1"],
              npc_lines: [], clue_ids: [], object_ids: [], objective: "Повторить",
              approaches: [{
                id: "ap_retry", title: "Повтор", description: "Сложнее",
                location_ids: ["loc_a"], requires: { mode: "all", predicates: [] },
                check: { trait: "int", difficulty: 14 },
                retry_of: { node_id: "n1", approach_id: "ap_check" },
                on_success: [{ kind: "give_item", target_id: "item_1" }], on_failure: [],
              }],
              unmatched: { description: "Провал", on_failure: [] },
            },
          ],
        },
        { number: 3, nodes: [{ id: "n3_end", kind: "ending", title: "Поздний финал", description: "Конец 3", branch_id: "br_b" }] },
      ],
      transitions: [
        { id: "t0", from_node_id: "n0", to_node_id: "n1", trigger: { kind: "ready" } },
        { id: "t1_ok", from_node_id: "n1", to_node_id: "n2_end", trigger: { kind: "approach", approach_id: "ap_check", outcome: "success" } },
        { id: "t1_fail", from_node_id: "n1", to_node_id: "n2_retry", trigger: { kind: "approach", approach_id: "ap_check", outcome: "failure" } },
        { id: "t1_fb_ok", from_node_id: "n1", to_node_id: "n2_end", trigger: { kind: "approach", approach_id: "$improvised", outcome: "success" } },
        { id: "t1_fb_fail", from_node_id: "n1", to_node_id: "n2_retry", trigger: { kind: "approach", approach_id: "$improvised", outcome: "failure" } },
        { id: "t1_unm", from_node_id: "n1", to_node_id: "n2_retry", trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" } },
        { id: "t2_ok", from_node_id: "n2_retry", to_node_id: "n3_end", trigger: { kind: "approach", approach_id: "ap_retry", outcome: "success" } },
        { id: "t2_fail", from_node_id: "n2_retry", to_node_id: "n3_end", trigger: { kind: "approach", approach_id: "ap_retry", outcome: "failure" } },
        { id: "t2_unm", from_node_id: "n2_retry", to_node_id: "n3_end", trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" } },
      ],
    },
  };
}

it("rejects schema_version 1 and any non-v2 document", () => {
  const resV1 = readAdventure(JSON.stringify({ ...exampleV2, schema_version: 1 }));
  expect(resV1.document).toBeNull();
  expect(resV1.issues).toEqual([
    { path: "schema_version", message: "Поддерживается только формат JSON v2 (schema_version: 2)." },
  ]);

  const resOther = readAdventure('{"schema_version": 99}');
  expect(resOther.document).toBeNull();
  expect(resOther.issues[0]?.path).toBe("schema_version");
});

it("accepts original and technical v2 graphs and rejects v2 schema and graph errors", () => {
  const origResult = readAdventure(JSON.stringify(exampleV2));
  expect(origResult.issues).toEqual([]);
  expect(origResult.document?.schema_version).toBe(2);

  const tech = technicalV2();
  expect(readAdventure(JSON.stringify(tech)).issues).toEqual([]);

  const extraField = readAdventure(JSON.stringify({ ...tech, dynamic_locations: [] }));
  expect(extraField.issues[0]?.path).toBe("dynamic_locations");

  const dup = structuredClone(tech);
  dup.adventure.transitions.push({
    id: "t_dup", from_node_id: "n1", to_node_id: "n2_end",
    trigger: { kind: "approach", approach_id: "ap_check", outcome: "success" },
  });
  expect(readAdventure(JSON.stringify(dup)).issues.some((i) => i.message.includes("дублирующаяся"))).toBe(true);

  const skipped = structuredClone(tech);
  skipped.adventure.turns[2].number = 3;
  skipped.adventure.turns[3].number = 4;
  expect(readAdventure(JSON.stringify(skipped)).issues[0]?.path).toBe("adventure.turns[2].number");

  const dangling = structuredClone(tech);
  dangling.adventure.transitions[0].to_node_id = "missing";
  expect(readAdventure(JSON.stringify(dangling)).issues[0]?.path).toBe("adventure.transitions[0].to_node_id");

  const missingOutcome = structuredClone(tech);
  missingOutcome.adventure.transitions = missingOutcome.adventure.transitions.filter((t) => t.id !== "t1_fail");
  expect(readAdventure(JSON.stringify(missingOutcome)).issues.some((i) => i.message.includes("n1"))).toBe(true);

  const badRetry = structuredClone(tech);
  const retryNode = badRetry.adventure.turns[2].nodes[1];
  if (retryNode.kind === "scene") retryNode.approaches[0].check!.difficulty = 11;
  expect(readAdventure(JSON.stringify(badRetry)).issues[0]?.path).toContain("difficulty");
});

it("round-trips optional interaction context and activation and rejects blank values", () => {
  const doc = structuredClone(technicalV2());
  const scene = doc.adventure.turns[1].nodes[0];
  if (scene.kind !== "scene") throw new Error("expected scene");
  scene.interaction_context = "По запросу можно показать запертую дверь и журнал у стены.";
  scene.approaches[0].activation = "Считается попытка уговорить стража. Не считается осмотр поста.";

  const first = readAdventure(JSON.stringify(doc));
  expect(first.issues).toEqual([]);
  const restored = JSON.parse(JSON.stringify(first.document));
  expect(restored.adventure.turns[1].nodes[0].interaction_context).toBe(scene.interaction_context);
  expect(restored.adventure.turns[1].nodes[0].approaches[0].activation).toBe(scene.approaches[0].activation);
  expect(readAdventure(JSON.stringify(restored)).issues).toEqual([]);

  const blank = structuredClone(doc);
  const blankScene = blank.adventure.turns[1].nodes[0];
  if (blankScene.kind !== "scene") throw new Error("expected scene");
  blankScene.interaction_context = "   ";
  blankScene.approaches[0].activation = "  ";
  const blankIssues = readAdventure(JSON.stringify(blank)).issues;
  expect(blankIssues.some((issue) => issue.path.endsWith(".interaction_context"))).toBe(true);
  expect(blankIssues.some((issue) => issue.path.endsWith(".activation"))).toBe(true);

  const empty = structuredClone(doc);
  const emptyScene = empty.adventure.turns[1].nodes[0];
  if (emptyScene.kind !== "scene") throw new Error("expected scene");
  emptyScene.interaction_context = "";
  emptyScene.approaches[0].activation = "";
  const emptyIssues = readAdventure(JSON.stringify(empty)).issues;
  expect(emptyIssues.some((issue) => issue.path.endsWith(".interaction_context"))).toBe(true);
  expect(emptyIssues.some((issue) => issue.path.endsWith(".activation"))).toBe(true);
});

it("validateAdventureStructure checks JSON object, schema_version 2, and schema only without reference checks", () => {
  expect(validateAdventureStructure(null)[0]?.path).toBe("(корень)");
  expect(validateAdventureStructure({ ...technicalV2(), schema_version: 1 })[0]?.path).toBe("schema_version");
  expect(validateAdventureStructure({ schema_version: 2, broken: true }).length).toBeGreaterThan(0);

  const dangling = structuredClone(technicalV2());
  dangling.adventure.transitions[0].to_node_id = "missing_destination";
  expect(validateAdventureStructure(dangling)).toEqual([]);
});
