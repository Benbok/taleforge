import { expect, it } from "vitest";
import { isV2Document, readAdventure, type AdventureDocumentV2 } from "./adventureDocument";
import example from "./adventure-v1.example.json";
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

it("accepts all example routes and the separate time-limit ending", () => {
  const result = readAdventure(JSON.stringify(example));
  expect(result.issues).toEqual([]);
  const doc = result.document;
  expect(doc && !isV2Document(doc)).toBe(true);
  if (doc && !isV2Document(doc)) {
    expect(doc.adventure.tasks[0].routes).toHaveLength(3);
    expect(doc.adventure.endings.filter(({ kind }) => kind === "limit")).toHaveLength(1);
  }
});

it("reports an invalid route step and a missing limit ending at their paths", () => {
  const document = structuredClone(example);
  document.adventure.tasks[0].routes[0].steps[0].approach_id = "missing";
  document.adventure.endings = document.adventure.endings.map((ending) => ({ ...ending, kind: "normal" }));
  const result = readAdventure(JSON.stringify(document));
  expect(result.document).toBeNull();
  expect(result.issues.map(({ path }) => path)).toEqual([
    "adventure.tasks[0].routes[0].steps[0].approach_id",
    "adventure.endings",
  ]);
});

it("rejects action locations outside their situation and unknown JSON fields", () => {
  const document = structuredClone(example);
  document.adventure.situations[0].approaches[0].location_ids = ["tomb"];
  expect(readAdventure(JSON.stringify(document)).issues[0]?.path).toBe(
    "adventure.situations[0].approaches[0].location_ids[0]",
  );
  expect(readAdventure(JSON.stringify({ ...example, dynamic_locations: [] })).issues[0]?.path).toBe(
    "dynamic_locations",
  );
});

it("rejects unknown traits, out-of-range difficulties, and self-requiring clue cycles", () => {
  const unknownTrait = structuredClone(example);
  unknownTrait.adventure.situations[0].approaches[0].check!.trait = "insight";
  expect(readAdventure(JSON.stringify(unknownTrait)).issues[0]?.path).toBe(
    "adventure.situations[0].approaches[0].check.trait",
  );

  const badDc = structuredClone(example);
  badDc.adventure.situations[0].approaches[0].check!.max_difficulty = 99;
  expect(readAdventure(JSON.stringify(badDc)).issues[0]?.path).toBe(
    "adventure.situations[0].approaches[0].check.max_difficulty",
  );

  const selfCycle = structuredClone(example);
  selfCycle.adventure.situations[0].approaches[0].requires = {
    mode: "all",
    predicates: [{ kind: "clue_revealed", target_id: "seal_order" }],
  };
  expect(readAdventure(JSON.stringify(selfCycle)).issues[0]?.path).toBe("adventure.clues[0].sources");

  const badGuide = structuredClone(example);
  badGuide.adventure.opening.guide_npc_id = "missing_npc";
  expect(readAdventure(JSON.stringify(badGuide)).issues[0]?.path).toBe("adventure.opening.guide_npc_id");
});

it("accepts original and technical v2 graphs and rejects v2 graph errors", () => {
  const origResult = readAdventure(JSON.stringify(exampleV2));
  expect(origResult.issues).toEqual([]);
  expect(origResult.document && isV2Document(origResult.document)).toBe(true);

  const tech = technicalV2();
  expect(readAdventure(JSON.stringify(tech)).issues).toEqual([]);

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
