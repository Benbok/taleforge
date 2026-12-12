import { checkAgainstSchema, type SchemaIssue } from "../../lib/jsonCheck";
import schemaV1 from "virtual:adventure-schema";
import schemaV2 from "virtual:adventure-schema-v2";

type Entry = { id: string; title: string; description: string };
type Predicate = {
  kind: "clue_revealed" | "passage_open" | "party_has_item" | "npc_attitude_at_least";
  target_id: string;
  at_least?: number;
};
export type Condition = { mode: "all" | "any"; predicates: Predicate[] };

export type Effect = {
  kind: "reveal_clue" | "open_passage" | "give_item" | "change_npc_attitude";
  target_id: string;
  min_delta?: number;
  max_delta?: number;
};

export type EffectV2 = {
  kind: "reveal_clue" | "open_passage" | "give_item" | "change_npc_attitude";
  target_id: string;
  delta?: number;
};

export type Approach = Entry & {
  location_ids: string[];
  requires: Condition;
  check?: { trait: string; min_difficulty: number; max_difficulty: number };
  on_success: Effect[];
  on_failure: Effect[];
};

export type ApproachV2 = Entry & {
  location_ids: string[];
  requires: Condition;
  check?: { trait: string; difficulty: number } | null;
  retry_of?: { node_id: string; approach_id: string } | null;
  on_success: EffectV2[];
  on_failure: EffectV2[];
};

export type FallbackV2 = {
  description: string;
  check: { trait: string; difficulty: number };
  on_success: EffectV2[];
  on_failure: EffectV2[];
};

export type UnmatchedV2 = {
  description: string;
  on_failure: EffectV2[];
};

export type NpcLineV2 = {
  npc_id: string;
  text: string;
};

export type BranchV2 = {
  id: string;
  title: string;
  description?: string;
};

export type OpeningNodeV2 = Entry & {
  kind: "opening";
  hook: string;
  team_prompt: string;
  guide_npc_id?: string | null;
  branch_id?: string | null;
  shared?: boolean;
  location_ids: string[];
  npc_ids: string[];
  npc_lines: NpcLineV2[];
  author_notes?: string;
};

export type SceneNodeV2 = Entry & {
  kind: "scene";
  branch_id?: string | null;
  shared?: boolean;
  location_ids: string[];
  npc_ids: string[];
  npc_lines: NpcLineV2[];
  clue_ids: string[];
  object_ids: string[];
  objective: string;
  approaches: ApproachV2[];
  fallback?: FallbackV2 | null;
  unmatched: UnmatchedV2;
  author_notes?: string;
};

export type EndingNodeV2 = Entry & {
  kind: "ending";
  branch_id?: string | null;
  shared?: boolean;
  author_notes?: string;
};

export type StoryNodeV2 = OpeningNodeV2 | SceneNodeV2 | EndingNodeV2;

export type TurnV2 = {
  number: number;
  nodes: StoryNodeV2[];
};

export type TransitionTriggerV2 =
  | { kind: "ready" }
  | { kind: "approach"; approach_id: string; outcome: "success" | "failure" };

export type TransitionV2 = {
  id: string;
  from_node_id: string;
  to_node_id: string;
  trigger: TransitionTriggerV2;
};

type Step = { situation_id: string; approach_id: string };
type StepV2 = { node_id: string; approach_id: string };
type Situation = Entry & {
  location_ids: string[];
  npc_ids: string[];
  clue_ids: string[];
  object_ids: string[];
  approaches: Approach[];
  author_notes?: string;
};
type Ending = Entry & { kind: "normal" | "limit"; author_notes?: string };
type Transition = { id: string; from: string; to: string; when: Condition };

type WorldData = {
  title: string;
  description: string;
  rules: string[];
  locations: (Entry & { parent_id?: string; features?: string[] })[];
  passages: (Entry & { from: string; to: string; direction?: string; open?: boolean; hidden?: boolean })[];
  factions: (Entry & { goals?: string[] })[];
  npcs: (Entry & { location_id: string; faction_id?: string; role?: string; motives?: string[]; attitude?: number; known_fact_ids: string[] })[];
  objects: (Entry & { location_id: string })[];
  items: (Entry & { location_id: string; container_id?: string; hidden?: boolean; consumable?: boolean })[];
};

export type AdventureDocumentV1 = {
  schema_version: 1;
  world: WorldData;
  adventure: {
    title: string;
    premise: string;
    opening: { hook: string; arrival: string; guide_npc_id: string | null; team_prompt: string };
    hero_requirements: string[];
    main_quest_id: string;
    quests: (Entry & { task_ids: string[] })[];
    tasks: (Entry & { stakes: string; completion: Condition; routes: (Entry & { steps: Step[] })[] })[];
    facts: (Entry & { visibility?: string })[];
    clues: (Entry & { fact_id: string; sources: Step[] })[];
    pregenerated_heroes: (Entry & { hook?: string })[];
    initial_state: {
      situation_id: string;
      location_id: string;
      existing_fact_ids: string[];
      revealed_clue_ids: string[];
      party_item_ids: string[];
    };
    situations: Situation[];
    transitions: Transition[];
    endings: Ending[];
  };
};

export type AdventureDocumentV2 = {
  schema_version: 2;
  world: WorldData;
  adventure: {
    title: string;
    premise: string;
    hero_requirements: string[];
    main_quest_id: string;
    quests: (Entry & { task_ids: string[] })[];
    tasks: (Entry & { stakes: string; completion: Condition; routes: (Entry & { steps: StepV2[] })[] })[];
    facts: (Entry & { visibility?: string })[];
    clues: (Entry & { fact_id: string; sources: StepV2[] })[];
    pregenerated_heroes: (Entry & { hook?: string })[];
    initial_state: {
      node_id?: string;
      location_id: string;
      existing_fact_ids: string[];
      revealed_clue_ids: string[];
      party_item_ids: string[];
    };
    branches: BranchV2[];
    turns: TurnV2[];
    transitions: TransitionV2[];
  };
};

export type AdventureDocument = AdventureDocumentV1 | AdventureDocumentV2;

export function isV2Document(doc: AdventureDocument): doc is AdventureDocumentV2 {
  return doc.schema_version === 2;
}

const SUPPORTED_TRAITS = new Set(["str", "dex", "con", "int", "wis", "cha"]);
const MIN_DIFFICULTY = 1;
const MAX_DIFFICULTY = 40;
const RESERVED_APPROACH_IDS = new Set(["$improvised", "$unmatched"]);

type Result = { document: AdventureDocument; issues: [] } | { document: null; issues: SchemaIssue[] };

export function validateAdventureDocument(value: unknown): SchemaIssue[] {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return [{ path: "(корень)", message: "Документ должен быть JSON-объектом." }];
  }
  const version = (value as Record<string, unknown>).schema_version;
  if (version !== 1 && version !== 2) {
    return [{ path: "schema_version", message: "Поддерживаются только schema_version 1 и 2." }];
  }
  const schema = version === 2 ? schemaV2 : schemaV1;
  const structural = checkAgainstSchema(value, schema as Parameters<typeof checkAgainstSchema>[1]);
  if (structural.length) return structural;
  if (version === 2) {
    return checkReferencesV2(value as AdventureDocumentV2);
  }
  return checkReferences(value as AdventureDocumentV1);
}

export function readAdventure(raw: string): Result {
  let value: unknown;
  try {
    value = JSON.parse(raw.replace(/^\uFEFF/, ""));
  } catch {
    return { document: null, issues: [{ path: "(корень)", message: "Некорректный JSON. Проверьте синтаксис файла." }] };
  }
  const issues = validateAdventureDocument(value);
  return issues.length ? { document: null, issues } : { document: value as AdventureDocument, issues: [] };
}

class RefHelper {
  issues: SchemaIssue[] = [];

  issue(path: string, message: string) {
    if (this.issues.length < 50) {
      this.issues.push({ path, message });
    }
  }

  index<T extends { id: string }>(entries: T[], path: string) {
    const byId = new Map<string, T>();
    entries.forEach((entry, i) => {
      if (byId.has(entry.id)) this.issue(`${path}[${i}].id`, `повторяющийся ID «${entry.id}»`);
      byId.set(entry.id, entry);
    });
    return byId;
  }

  reference<T>(entries: Map<string, T>, id: string | undefined | null, path: string): T | undefined {
    if (id === undefined || id === null) return undefined;
    const entry = entries.get(id);
    if (!entry) this.issue(path, `неизвестный ID «${id}»`);
    return entry;
  }

  references<T>(entries: Map<string, T>, ids: string[], path: string) {
    const seen = new Set<string>();
    ids.forEach((id, i) => {
      const field = `${path}[${i}]`;
      this.reference(entries, id, field);
      if (seen.has(id)) this.issue(field, `повторяющийся ID «${id}»`);
      seen.add(id);
    });
  }
}

function checkWorld(rc: RefHelper, world: WorldData, facts: Map<string, Entry>) {
  const locations = rc.index(world.locations, "world.locations");
  const passages = rc.index(world.passages, "world.passages");
  const factions = rc.index(world.factions, "world.factions");
  const npcs = rc.index(world.npcs, "world.npcs");
  const objects = rc.index(world.objects, "world.objects");
  const items = rc.index(world.items, "world.items");

  world.locations.forEach(({ id, parent_id }, i) => {
    const path = `world.locations[${i}].parent_id`;
    rc.reference(locations, parent_id, path);
    const ancestors = new Set([id]);
    for (let parent = parent_id; parent; parent = locations.get(parent)?.parent_id) {
      if (ancestors.has(parent)) {
        rc.issue(path, "вложенность локаций образует цикл");
        break;
      }
      ancestors.add(parent);
    }
  });
  world.passages.forEach(({ from, to }, i) => {
    rc.reference(locations, from, `world.passages[${i}].from`);
    rc.reference(locations, to, `world.passages[${i}].to`);
  });
  world.npcs.forEach((npc, i) => {
    const path = `world.npcs[${i}]`;
    rc.reference(locations, npc.location_id, `${path}.location_id`);
    rc.reference(factions, npc.faction_id, `${path}.faction_id`);
    rc.references(facts, npc.known_fact_ids, `${path}.known_fact_ids`);
  });
  world.objects.forEach(({ location_id }, i) => rc.reference(locations, location_id, `world.objects[${i}].location_id`));
  world.items.forEach(({ location_id, container_id }, i) => {
    const path = `world.items[${i}]`;
    rc.reference(locations, location_id, `${path}.location_id`);
    const container = rc.reference(objects, container_id, `${path}.container_id`);
    if (container && container.location_id !== location_id) {
      rc.issue(`${path}.container_id`, "контейнер находится в другой локации");
    }
  });

  return { locations, passages, factions, npcs, objects, items };
}

function checkCondition(
  rc: RefHelper,
  predicatesMap: Record<string, Map<string, Entry>>,
  value: Condition,
  path: string,
  required = false,
) {
  if (!value.predicates.length && (required || value.mode === "any")) {
    rc.issue(path, "нужно хотя бы одно условие");
  }
  value.predicates.forEach((predicate, i) => {
    const part = `${path}.predicates[${i}]`;
    rc.reference<Entry>(predicatesMap[predicate.kind], predicate.target_id, `${part}.target_id`);
    if ((predicate.kind === "npc_attitude_at_least") !== (predicate.at_least !== undefined)) {
      rc.issue(`${part}.at_least`, "порог обязателен только для проверки отношения NPC");
    }
  });
}

function withoutMissingClues(cond: Condition, known: Set<string>): boolean {
  if (!cond.predicates.length) return cond.mode === "all";
  const results = cond.predicates.map((p) => (p.kind === "clue_revealed" ? known.has(p.target_id) : true));
  return cond.mode === "all" ? results.every(Boolean) : results.some(Boolean);
}

function checkReferences({ world, adventure }: AdventureDocumentV1): SchemaIssue[] {
  const rc = new RefHelper();
  const facts = rc.index(adventure.facts, "adventure.facts");
  const { locations, passages, npcs, objects, items } = checkWorld(rc, world, facts);
  const quests = rc.index(adventure.quests, "adventure.quests");
  const tasks = rc.index(adventure.tasks, "adventure.tasks");
  const clues = rc.index(adventure.clues, "adventure.clues");
  const situations = rc.index(adventure.situations, "adventure.situations");
  const endings = rc.index(adventure.endings, "adventure.endings");
  const nodes = rc.index<Entry>([...adventure.situations, ...adventure.endings], "adventure.graph_nodes");
  rc.index(adventure.transitions, "adventure.transitions");
  rc.index(adventure.pregenerated_heroes, "adventure.pregenerated_heroes");

  const predicates = { clue_revealed: clues, passage_open: passages, party_has_item: items, npc_attitude_at_least: npcs };
  const effectsMap = { reveal_clue: clues, open_passage: passages, give_item: items, change_npc_attitude: npcs };

  function checkEffects(list: Effect[], path: string) {
    list.forEach((effect, i) => {
      const part = `${path}[${i}]`;
      rc.reference<Entry>(effectsMap[effect.kind], effect.target_id, `${part}.target_id`);
      const { min_delta: min, max_delta: max } = effect;
      if (effect.kind === "change_npc_attitude") {
        if (min === undefined || max === undefined || min > max) rc.issue(part, "задайте корректный диапазон изменения отношения");
      } else if (min !== undefined || max !== undefined) {
        rc.issue(part, "диапазон применяется только к изменению отношения NPC");
      }
    });
  }
  function step(value: Step, path: string) {
    const situation = rc.reference(situations, value.situation_id, `${path}.situation_id`);
    const approach = situation?.approaches.find((entry) => entry.id === value.approach_id);
    if (situation && !approach) rc.issue(`${path}.approach_id`, `способ «${value.approach_id}» отсутствует в ситуации «${situation.id}»`);
    return approach;
  }

  rc.reference(quests, adventure.main_quest_id, "adventure.main_quest_id");
  adventure.quests.forEach(({ task_ids }, i) => rc.references(tasks, task_ids, `adventure.quests[${i}].task_ids`));
  adventure.tasks.forEach((task, i) => {
    const path = `adventure.tasks[${i}]`;
    checkCondition(rc, predicates, task.completion, `${path}.completion`, true);
    rc.index(task.routes, `${path}.routes`);
    task.routes.forEach((route, j) => route.steps.forEach((value, k) => step(value, `${path}.routes[${j}].steps[${k}]`)));
  });
  adventure.clues.forEach((clue, i) => {
    const path = `adventure.clues[{i}]`.replace("{i}", String(i));
    rc.reference(facts, clue.fact_id, `${path}.fact_id`);
    clue.sources.forEach((source, j) => {
      const sourcePath = `${path}.sources[${j}]`;
      const approach = step(source, sourcePath);
      if (approach && ![...approach.on_success, ...approach.on_failure].some(
        (effect) => effect.kind === "reveal_clue" && effect.target_id === clue.id,
      )) rc.issue(sourcePath, `способ не раскрывает улику «${clue.id}»`);
    });
  });
  const opening = adventure.opening;
  if (opening.guide_npc_id !== null) {
    rc.reference(npcs, opening.guide_npc_id, "adventure.opening.guide_npc_id");
  }
  const start = adventure.initial_state;
  const initialSituation = rc.reference(situations, start.situation_id, "adventure.initial_state.situation_id");
  rc.reference(locations, start.location_id, "adventure.initial_state.location_id");
  if (initialSituation && !initialSituation.location_ids.includes(start.location_id)) {
    rc.issue("adventure.initial_state.location_id", "стартовая локация должна входить в стартовую ситуацию");
  }
  rc.references(facts, start.existing_fact_ids, "adventure.initial_state.existing_fact_ids");
  rc.references(clues, start.revealed_clue_ids, "adventure.initial_state.revealed_clue_ids");
  rc.references(items, start.party_item_ids, "adventure.initial_state.party_item_ids");
  adventure.situations.forEach((situation, i) => {
    const path = `adventure.situations[${i}]`;
    rc.references(locations, situation.location_ids, `${path}.location_ids`);
    rc.references(npcs, situation.npc_ids, `${path}.npc_ids`);
    rc.references(clues, situation.clue_ids, `${path}.clue_ids`);
    rc.references(objects, situation.object_ids, `${path}.object_ids`);
    rc.index(situation.approaches, `${path}.approaches`);
    situation.approaches.forEach((approach, j) => {
      const part = `${path}.approaches[${j}]`;
      approach.location_ids.forEach((id, k) => {
        if (!situation.location_ids.includes(id)) rc.issue(`${part}.location_ids[${k}]`, `локация «${id}» не входит в ситуацию`);
      });
      checkCondition(rc, predicates, approach.requires, `${part}.requires`);
      checkEffects(approach.on_success, `${part}.on_success`);
      checkEffects(approach.on_failure, `${part}.on_failure`);
      if (approach.check) {
        if (!SUPPORTED_TRAITS.has(approach.check.trait)) rc.issue(`${part}.check.trait`, `неизвестная характеристика «${approach.check.trait}»`);
        if (approach.check.min_difficulty < MIN_DIFFICULTY || approach.check.min_difficulty > MAX_DIFFICULTY) {
          rc.issue(`${part}.check.min_difficulty`, `сложность должна быть от ${MIN_DIFFICULTY} до ${MAX_DIFFICULTY}`);
        }
        if (approach.check.max_difficulty < MIN_DIFFICULTY || approach.check.max_difficulty > MAX_DIFFICULTY) {
          rc.issue(`${part}.check.max_difficulty`, `сложность должна быть от ${MIN_DIFFICULTY} до ${MAX_DIFFICULTY}`);
        }
        if (approach.check.min_difficulty > approach.check.max_difficulty) rc.issue(`${part}.check`, "некорректный диапазон сложности");
      }
      if (!approach.check && approach.on_failure.length) rc.issue(`${part}.on_failure`, "последствия провала требуют проверки");
    });
  });
  const edges = new Map<string, string[]>();
  adventure.transitions.forEach(({ from, to, when }, i) => {
    const path = `adventure.transitions[${i}]`;
    rc.reference(situations, from, `${path}.from`);
    rc.reference(nodes, to, `${path}.to`);
    if (endings.get(to)?.kind === "limit") rc.issue(`${path}.to`, "финал по лимиту срабатывает отдельно");
    checkCondition(rc, predicates, when, `${path}.when`);
    const destinations = edges.get(from) ?? [];
    destinations.push(to);
    edges.set(from, destinations);
  });
  const reachable = new Set([start.situation_id]);
  for (const id of reachable) {
    for (const to of edges.get(id) ?? []) reachable.add(to);
  }
  if (adventure.endings.filter(({ kind }) => kind === "limit").length !== 1) {
    rc.issue("adventure.endings", "нужен ровно один финал по лимиту");
  }
  if (!adventure.endings.some(({ id, kind }) => kind === "normal" && reachable.has(id))) {
    rc.issue("adventure.transitions", "из стартовой ситуации должен быть маршрут к обычному финалу");
  }

  const clueReachable = new Set<string>(situations.has(start.situation_id) ? [start.situation_id] : []);
  const revealedClues = new Set<string>(start.revealed_clue_ids.filter((id) => clues.has(id)));
  let changed = true;
  while (changed) {
    changed = false;
    for (const transition of adventure.transitions) {
      if (clueReachable.has(transition.from) && situations.has(transition.to) && !clueReachable.has(transition.to)) {
        if (withoutMissingClues(transition.when, revealedClues)) {
          clueReachable.add(transition.to);
          changed = true;
        }
      }
    }
    for (const sid of [...clueReachable]) {
      const sit = situations.get(sid);
      if (!sit) continue;
      for (const approach of sit.approaches) {
        if (!withoutMissingClues(approach.requires, revealedClues)) continue;
        for (const effect of [...approach.on_success, ...approach.on_failure]) {
          if (effect.kind === "reveal_clue" && clues.has(effect.target_id) && !revealedClues.has(effect.target_id)) {
            revealedClues.add(effect.target_id);
            changed = true;
          }
        }
      }
    }
  }
  adventure.clues.forEach((clue, i) => {
    if (!revealedClues.has(clue.id)) {
      rc.issue(`adventure.clues[${i}].sources`, `улика «${clue.id}» недостижима или требует саму себя`);
    }
  });
  return rc.issues;
}

function checkReferencesV2({ world, adventure }: AdventureDocumentV2): SchemaIssue[] {
  const rc = new RefHelper();
  const facts = rc.index(adventure.facts, "adventure.facts");
  const { locations, passages, npcs, objects, items } = checkWorld(rc, world, facts);
  const quests = rc.index(adventure.quests, "adventure.quests");
  const tasks = rc.index(adventure.tasks, "adventure.tasks");
  const clues = rc.index(adventure.clues, "adventure.clues");
  const branches = rc.index(adventure.branches, "adventure.branches");
  rc.index(adventure.pregenerated_heroes, "adventure.pregenerated_heroes");
  rc.index(adventure.transitions, "adventure.transitions");

  const predicates = { clue_revealed: clues, passage_open: passages, party_has_item: items, npc_attitude_at_least: npcs };
  const effectsMap = { reveal_clue: clues, open_passage: passages, give_item: items, change_npc_attitude: npcs };

  function checkEffects(list: EffectV2[], path: string) {
    list.forEach((effect, i) => {
      const part = `${path}[${i}]`;
      rc.reference<Entry>(effectsMap[effect.kind], effect.target_id, `${part}.target_id`);
      if (effect.kind === "change_npc_attitude") {
        if (typeof effect.delta !== "number" || !Number.isInteger(effect.delta)) {
          rc.issue(part, "изменение отношения NPC требует целого числа delta");
        }
      } else if (effect.delta !== undefined) {
        rc.issue(part, "поле delta применяется только к изменению отношения NPC");
      }
    });
  }

  function checkObj(check: { trait: string; difficulty: number }, path: string) {
    if (!SUPPORTED_TRAITS.has(check.trait)) rc.issue(`${path}.trait`, `неизвестная характеристика «${check.trait}»`);
    if (!Number.isInteger(check.difficulty) || check.difficulty < MIN_DIFFICULTY || check.difficulty > MAX_DIFFICULTY) {
      rc.issue(`${path}.difficulty`, `сложность должна быть от ${MIN_DIFFICULTY} до ${MAX_DIFFICULTY}`);
    }
  }

  const nodes = new Map<string, StoryNodeV2>();
  const nodePaths = new Map<string, string>();
  const turnOf = new Map<string, number>();
  const sceneNodes = new Map<string, SceneNodeV2>();
  const endingNodes = new Map<string, EndingNodeV2>();
  const nodeApproaches = new Map<string, Map<string, ApproachV2>>();
  const seenTurns = new Set<number>();
  let openingNode: OpeningNodeV2 | null = null;

  adventure.turns.forEach((turn, tIdx) => {
    const tPath = `adventure.turns[${tIdx}]`;
    if (seenTurns.has(turn.number)) rc.issue(`${tPath}.number`, `повторяющийся номер хода ${turn.number}`);
    seenTurns.add(turn.number);
    if (turn.number !== tIdx) rc.issue(`${tPath}.number`, `ожидался последовательный номер хода ${tIdx}, получен ${turn.number}`);
    if (turn.number === 0 && turn.nodes.length !== 1) {
      rc.issue(`${tPath}.nodes`, "на ходу 0 должен быть ровно один узел завязки");
    }

    turn.nodes.forEach((node, nIdx) => {
      const nPath = `${tPath}.nodes[${nIdx}]`;
      if (nodes.has(node.id)) rc.issue(`${nPath}.id`, `повторяющийся ID узла «${node.id}»`);
      nodes.set(node.id, node);
      nodePaths.set(node.id, nPath);
      turnOf.set(node.id, turn.number);

      if (turn.number === 0 && node.kind !== "opening") rc.issue(`${nPath}.kind`, "на ходу 0 допускается только kind='opening'");
      if (turn.number > 0 && node.kind === "opening") rc.issue(`${nPath}.kind`, "узел с kind='opening' допускается только на ходу 0");

      const shared = Boolean(node.shared);
      const branchId = node.branch_id ?? null;
      if (node.kind === "scene") {
        if (shared && branchId !== null) rc.issue(`${nPath}.branch_id`, `общий узел «${node.id}» не должен указывать branch_id`);
        else if (!shared && branchId === null) rc.issue(`${nPath}.branch_id`, `сцена «${node.id}» должна указывать branch_id или shared=true`);
      }
      if (branchId !== null) rc.reference(branches, branchId, `${nPath}.branch_id`);

      if (node.kind === "opening") {
        if (!openingNode) openingNode = node;
        rc.references(locations, node.location_ids, `${nPath}.location_ids`);
        rc.references(npcs, node.npc_ids, `${nPath}.npc_ids`);
        if (node.guide_npc_id !== undefined && node.guide_npc_id !== null) {
          rc.reference(npcs, node.guide_npc_id, `${nPath}.guide_npc_id`);
        }
        const npcSet = new Set(node.npc_ids);
        node.npc_lines.forEach((line, lIdx) => {
          const lPath = `${nPath}.npc_lines[${lIdx}].npc_id`;
          rc.reference(npcs, line.npc_id, lPath);
          if (npcs.has(line.npc_id) && !npcSet.has(line.npc_id)) {
            rc.issue(lPath, `NPC «${line.npc_id}» не входит в npc_ids узла «${node.id}»`);
          }
        });
      } else if (node.kind === "scene") {
        sceneNodes.set(node.id, node);
        rc.references(locations, node.location_ids, `${nPath}.location_ids`);
        rc.references(npcs, node.npc_ids, `${nPath}.npc_ids`);
        rc.references(clues, node.clue_ids, `${nPath}.clue_ids`);
        rc.references(objects, node.object_ids, `${nPath}.object_ids`);
        const npcSet = new Set(node.npc_ids);
        node.npc_lines.forEach((line, lIdx) => {
          const lPath = `${nPath}.npc_lines[${lIdx}].npc_id`;
          rc.reference(npcs, line.npc_id, lPath);
          if (npcs.has(line.npc_id) && !npcSet.has(line.npc_id)) {
            rc.issue(lPath, `NPC «${line.npc_id}» не входит в npc_ids узла «${node.id}»`);
          }
        });

        const apMap = rc.index(node.approaches, `${nPath}.approaches`);
        nodeApproaches.set(node.id, apMap);
        node.approaches.forEach((action, aIdx) => {
          const aPath = `${nPath}.approaches[${aIdx}]`;
          if (RESERVED_APPROACH_IDS.has(action.id)) rc.issue(`${aPath}.id`, `идентификатор «${action.id}» зарезервирован`);
          action.location_ids.forEach((lid, k) => {
            if (!node.location_ids.includes(lid)) rc.issue(`${aPath}.location_ids[${k}]`, `локация «${lid}» не входит в узел «${node.id}»`);
          });
          checkCondition(rc, predicates, action.requires, `${aPath}.requires`);
          checkEffects(action.on_success, `${aPath}.on_success`);
          checkEffects(action.on_failure, `${aPath}.on_failure`);
          if (action.check) checkObj(action.check, `${aPath}.check`);
          else if (action.on_failure.length) rc.issue(`${aPath}.on_failure`, "последствия провала требуют проверки");
        });
        if (node.fallback) {
          checkObj(node.fallback.check, `${nPath}.fallback.check`);
          checkEffects(node.fallback.on_success, `${nPath}.fallback.on_success`);
          checkEffects(node.fallback.on_failure, `${nPath}.fallback.on_failure`);
        }
        checkEffects(node.unmatched.on_failure, `${nPath}.unmatched.on_failure`);
      } else {
        endingNodes.set(node.id, node);
      }
    });
  });

  if (!endingNodes.size) rc.issue("adventure.turns", "в графе должен быть хотя бы один финал (kind='ending')");

  const start = adventure.initial_state;
  const openNode = openingNode as OpeningNodeV2 | null;
  if (start.node_id !== undefined) {
    if (openNode && start.node_id !== openNode.id) rc.issue("adventure.initial_state.node_id", "стартовый node_id должен совпадать с завязкой хода 0");
    else if (!openNode) rc.reference(nodes, start.node_id, "adventure.initial_state.node_id");
  }
  rc.reference(locations, start.location_id, "adventure.initial_state.location_id");
  if (openNode && !openNode.location_ids.includes(start.location_id)) {
    rc.issue("adventure.initial_state.location_id", "стартовая локация должна входить в узел завязки");
  }
  rc.references(facts, start.existing_fact_ids, "adventure.initial_state.existing_fact_ids");
  rc.references(clues, start.revealed_clue_ids, "adventure.initial_state.revealed_clue_ids");
  rc.references(items, start.party_item_ids, "adventure.initial_state.party_item_ids");

  function resolveNodeAction(nodeId: string, approachId: string, path: string): { on_success: EffectV2[]; on_failure: EffectV2[] } | undefined {
    const node = rc.reference(sceneNodes, nodeId, `${path}.node_id`);
    if (!node) return undefined;
    if (approachId === "$improvised") {
      if (!node.fallback) rc.issue(`${path}.approach_id`, `в узле «${nodeId}» не задан fallback ($improvised)`);
      return node.fallback ?? undefined;
    }
    if (approachId === "$unmatched") return { on_success: [], on_failure: node.unmatched.on_failure };
    return rc.reference(nodeApproaches.get(nodeId) ?? new Map(), approachId, `${path}.approach_id`);
  }

  rc.reference(quests, adventure.main_quest_id, "adventure.main_quest_id");
  adventure.quests.forEach(({ task_ids }, i) => rc.references(tasks, task_ids, `adventure.quests[${i}].task_ids`));
  adventure.tasks.forEach((task, i) => {
    const path = `adventure.tasks[${i}]`;
    checkCondition(rc, predicates, task.completion, `${path}.completion`, true);
    rc.index(task.routes, `${path}.routes`);
    task.routes.forEach((route, j) =>
      route.steps.forEach((s, k) => resolveNodeAction(s.node_id, s.approach_id, `${path}.routes[${j}].steps[${k}]`)),
    );
  });
  adventure.clues.forEach((clue, i) => {
    const path = `adventure.clues[${i}]`;
    rc.reference(facts, clue.fact_id, `${path}.fact_id`);
    clue.sources.forEach((source, j) => {
      const sPath = `${path}.sources[${j}]`;
      const act = resolveNodeAction(source.node_id, source.approach_id, sPath);
      if (act && ![...act.on_success, ...act.on_failure].some((e) => e.kind === "reveal_clue" && e.target_id === clue.id)) {
        rc.issue(sPath, `способ не раскрывает улику «${clue.id}»`);
      }
    });
  });

  const seenTriggers = new Map<string, number>();
  const edges = new Map<string, string[]>();
  const failureSources = new Set<string>();

  adventure.transitions.forEach((tr, i) => {
    const path = `adventure.transitions[${i}]`;
    const src = rc.reference(nodes, tr.from_node_id, `${path}.from_node_id`);
    const dst = rc.reference(nodes, tr.to_node_id, `${path}.to_node_id`);
    if (src && dst) {
      if (src.kind === "ending") rc.issue(`${path}.from_node_id`, `финал «${src.id}» не может иметь исходящих переходов`);
      const srcTurn = turnOf.get(src.id)!;
      const dstTurn = turnOf.get(dst.id)!;
      if (dstTurn !== srcTurn + 1) {
        rc.issue(`${path}.to_node_id`, `переход из «${src.id}» (ход ${srcTurn}) в «${dst.id}» (ход ${dstTurn}) должен вести ровно на один ход вперёд`);
      }

      if (src.kind === "opening") {
        if (tr.trigger.kind !== "ready") rc.issue(`${path}.trigger`, `из завязки «${src.id}» допускается только триггер ready`);
        const key = `${src.id}::ready::`;
        if (seenTriggers.has(key)) rc.issue(path, `дублирующийся переход ready из узла «${src.id}»`);
        else seenTriggers.set(key, i);
      } else if (src.kind === "scene") {
        if (tr.trigger.kind !== "approach") {
          rc.issue(`${path}.trigger`, `из сцены «${src.id}» требуется триггер approach`);
        } else {
          const { approach_id: apId, outcome } = tr.trigger;
          if (apId === "$improvised") {
            if (!src.fallback) rc.issue(`${path}.trigger.approach_id`, `в узле «${src.id}» нет fallback для $improvised`);
          } else if (apId === "$unmatched") {
            if (outcome !== "failure") rc.issue(`${path}.trigger.outcome`, `триггер $unmatched в узле «${src.id}» допускает только исход failure`);
          } else {
            const ap = nodeApproaches.get(src.id)?.get(apId);
            if (!ap) rc.issue(`${path}.trigger.approach_id`, `способ «${apId}» отсутствует в узле «${src.id}»`);
            else if (!ap.check && outcome === "failure") {
              rc.issue(`${path}.trigger.outcome`, `автоматический способ «${apId}» в узле «${src.id}» не может иметь исход failure`);
            }
          }
          const key = `${src.id}::${apId}::${outcome}`;
          if (seenTriggers.has(key)) rc.issue(path, `дублирующаяся стрелка из узла «${src.id}» для (${apId}, ${outcome})`);
          else seenTriggers.set(key, i);
          if (outcome === "failure") failureSources.add(`${src.id}::${apId}::${dst.id}`);
        }
      }
    }
    const list = edges.get(tr.from_node_id) ?? [];
    list.push(tr.to_node_id);
    edges.set(tr.from_node_id, list);
  });

  adventure.turns.forEach((turn, tIdx) => {
    turn.nodes.forEach((node, nIdx) => {
      const nPath = `adventure.turns[${tIdx}].nodes[${nIdx}]`;
      if (node.kind === "opening") {
        if (!seenTriggers.has(`${node.id}::ready::`)) {
          rc.issue("adventure.transitions", `отсутствует переход ready из завязки «${node.id}»`);
        }
      } else if (node.kind === "scene") {
        node.approaches.forEach((action, aIdx) => {
          if (!seenTriggers.has(`${node.id}::${action.id}::success`)) {
            rc.issue(`${nPath}.approaches[${aIdx}]`, `в узле «${node.id}» отсутствует переход для (${action.id}, success)`);
          }
          if (action.check && !seenTriggers.has(`${node.id}::${action.id}::failure`)) {
            rc.issue(`${nPath}.approaches[${aIdx}]`, `в узле «${node.id}» отсутствует переход для (${action.id}, failure)`);
          }
        });
        if (node.fallback) {
          for (const outcome of ["success", "failure"] as const) {
            if (!seenTriggers.has(`${node.id}::$improvised::${outcome}`)) {
              rc.issue(`${nPath}.fallback`, `в узле «${node.id}» отсутствует переход для ($improvised, ${outcome})`);
            }
          }
        }
        if (!seenTriggers.has(`${node.id}::$unmatched::failure`)) {
          rc.issue(`${nPath}.unmatched`, `в узле «${node.id}» отсутствует переход для ($unmatched, failure)`);
        }

        node.approaches.forEach((action, aIdx) => {
          if (!action.retry_of) return;
          const rPath = `${nPath}.approaches[${aIdx}].retry_of`;
          const prevNode = rc.reference(sceneNodes, action.retry_of.node_id, `${rPath}.node_id`);
          let prevCheck: { trait: string; difficulty: number } | null | undefined;
          if (prevNode) {
            if (action.retry_of.approach_id === "$improvised") {
              if (!prevNode.fallback) rc.issue(`${rPath}.approach_id`, `в узле «${prevNode.id}» нет fallback для $improvised`);
              prevCheck = prevNode.fallback?.check;
            } else {
              const prevAp = rc.reference(nodeApproaches.get(prevNode.id) ?? new Map(), action.retry_of.approach_id, `${rPath}.approach_id`);
              prevCheck = prevAp?.check;
            }
          }
          if (!failureSources.has(`${action.retry_of.node_id}::${action.retry_of.approach_id}::${node.id}`)) {
            rc.issue(rPath, `повтор в узле «${node.id}» должен вестись по стрелке failure из (${action.retry_of.node_id}, ${action.retry_of.approach_id})`);
          }
          if (!action.check || !prevCheck) {
            rc.issue(`${nPath}.approaches[${aIdx}].check`, `повторная попытка в узле «${node.id}» и исходный способ должны иметь проверку`);
          } else if (action.check.difficulty <= prevCheck.difficulty) {
            rc.issue(`${nPath}.approaches[${aIdx}].check.difficulty`, `в узле «${node.id}» сложность повтора (${action.check.difficulty}) должна быть выше исходной (${prevCheck.difficulty})`);
          }
        });
      }
    });
  });

  if (openNode) {
    const reachable = new Set([openNode.id]);
    for (const id of reachable) {
      for (const to of edges.get(id) ?? []) reachable.add(to);
    }
    nodes.forEach((_node, nid) => {
      if (!reachable.has(nid)) rc.issue(`${nodePaths.get(nid)}.id`, `узел «${nid}» недостижим из стартовой завязки`);
    });
    if (![...endingNodes.keys()].some((id) => reachable.has(id))) {
      rc.issue("adventure.transitions", "из завязки должен быть маршрут хотя бы к одному финалу");
    }

    const clueReachable = new Set<string>([openNode.id]);
    const revealedClues = new Set<string>(start.revealed_clue_ids.filter((id) => clues.has(id)));
    let changed = true;
    while (changed) {
      changed = false;
      for (const nid of [...clueReachable]) {
        const node = nodes.get(nid);
        if (!node) continue;
        const allowedTriggers = new Set<string>();
        const availableEffects: EffectV2[] = [];
        if (node.kind === "opening") {
          allowedTriggers.add("ready");
        } else if (node.kind === "scene") {
          for (const action of node.approaches) {
            if (withoutMissingClues(action.requires, revealedClues)) {
              allowedTriggers.add(action.id);
              availableEffects.push(...action.on_success, ...action.on_failure);
            }
          }
          if (node.fallback) {
            allowedTriggers.add("$improvised");
            availableEffects.push(...node.fallback.on_success, ...node.fallback.on_failure);
          }
          allowedTriggers.add("$unmatched");
          availableEffects.push(...node.unmatched.on_failure);
        }
        for (const eff of availableEffects) {
          if (eff.kind === "reveal_clue" && clues.has(eff.target_id) && !revealedClues.has(eff.target_id)) {
            revealedClues.add(eff.target_id);
            changed = true;
          }
        }
        for (const tr of adventure.transitions) {
          if (tr.from_node_id !== nid) continue;
          const trigId = tr.trigger.kind === "ready" ? "ready" : tr.trigger.approach_id;
          if (allowedTriggers.has(trigId) && !clueReachable.has(tr.to_node_id)) {
            clueReachable.add(tr.to_node_id);
            changed = true;
          }
        }
      }
    }
    adventure.clues.forEach((clue, i) => {
      if (!revealedClues.has(clue.id)) {
        rc.issue(`adventure.clues[${i}].sources`, `улика «${clue.id}» недостижима или требует саму себя`);
      }
    });
  }

  return rc.issues;
}
