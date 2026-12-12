import type { SchemaIssue } from "../../lib/jsonCheck";
import type {
  AdventureDocumentV2,
  BranchV2,
  StoryNodeV2,
  TransitionTriggerV2,
  TransitionV2,
} from "./adventureDocument";

export function slugifyId(prefix: string, existing: Set<string>): string {
  let n = 1;
  while (existing.has(`${prefix}_${n}`)) n++;
  return `${prefix}_${n}`;
}

export function triggerKey(trigger: TransitionTriggerV2): string {
  if (trigger.kind === "ready") return "ready::";
  return `approach::${trigger.approach_id}::${trigger.outcome}`;
}

export function sameTrigger(a: TransitionTriggerV2, b: TransitionTriggerV2): boolean {
  return triggerKey(a) === triggerKey(b);
}

export function triggerLabel(trigger: TransitionTriggerV2, node?: StoryNodeV2): string {
  if (trigger.kind === "ready") return "ready";
  const outcome = trigger.outcome === "success" ? "успех" : "провал";
  if (trigger.approach_id === "$improvised") return `$improvised · ${outcome}`;
  if (trigger.approach_id === "$unmatched") return `$unmatched · ${outcome}`;
  const apTitle =
    node?.kind === "scene"
      ? node.approaches.find((a) => a.id === trigger.approach_id)?.title ?? trigger.approach_id
      : trigger.approach_id;
  return `${apTitle} · ${outcome}`;
}

export function triggerActionName(trigger: TransitionTriggerV2, node?: StoryNodeV2): string {
  if (trigger.kind === "ready") return "Старт";
  if (trigger.approach_id === "$improvised") return "Импровизация";
  if (trigger.approach_id === "$unmatched") return "$unmatched";
  if (node?.kind === "scene") {
    return node.approaches.find((a) => a.id === trigger.approach_id)?.title ?? trigger.approach_id;
  }
  return trigger.approach_id;
}

export function countMissingOutputs(
  node: StoryNodeV2,
  transitions: TransitionV2[],
): number {
  const keys = new Set(
    transitions.filter((t) => t.from_node_id === node.id).map((t) => triggerKey(t.trigger)),
  );
  if (node.kind === "opening") {
    return keys.has("ready::") ? 0 : 1;
  }
  if (node.kind === "ending") return 0;

  let missing = 0;
  for (const ap of node.approaches) {
    if (!keys.has(`approach::${ap.id}::success`)) missing++;
    if (ap.check && !keys.has(`approach::${ap.id}::failure`)) missing++;
  }
  if (node.fallback) {
    if (!keys.has("approach::$improvised::success")) missing++;
    if (!keys.has("approach::$improvised::failure")) missing++;
  }
  if (!keys.has("approach::$unmatched::failure")) missing++;
  return missing;
}

export function sortNodesForDisplay(
  nodes: StoryNodeV2[],
  branches: BranchV2[],
): StoryNodeV2[] {
  const branchOrder = new Map<string, number>();
  branches.forEach((b, idx) => branchOrder.set(b.id, idx + 1));

  return [...nodes]
    .map((node, originalIdx) => ({
      node,
      originalIdx,
      rank: node.shared || !node.branch_id ? 0 : (branchOrder.get(node.branch_id) ?? 999),
    }))
    .sort((a, b) => a.rank - b.rank || a.originalIdx - b.originalIdx)
    .map((item) => item.node);
}

export type MissingTransitionHint = {
  nodeId: string;
  trigger: TransitionTriggerV2;
};

export function parseMissingTransitionIssue(
  issue: SchemaIssue,
  document: AdventureDocumentV2,
): MissingTransitionHint | null {
  const readyMatch = issue.message.match(/отсутствует переход ready из завязки «([^»]+)»/);
  if (readyMatch) {
    return { nodeId: readyMatch[1], trigger: { kind: "ready" } };
  }
  const apMatch = issue.message.match(
    /в узле «([^»]+)» отсутствует переход для \(([^,]+),\s*(success|failure)\)/,
  );
  if (apMatch) {
    const [, nodeId, approachId, outcome] = apMatch;
    const exists = document.adventure.turns.some((t) => t.nodes.some((n) => n.id === nodeId));
    if (!exists) return null;
    return {
      nodeId,
      trigger: {
        kind: "approach",
        approach_id: approachId.trim(),
        outcome: outcome as "success" | "failure",
      },
    };
  }
  return null;
}

export function resolveIssueNodeId(
  issue: SchemaIssue,
  document: AdventureDocumentV2,
): string | null {
  const turnNodeMatch = issue.path.match(/^adventure\.turns\[(\d+)\]\.nodes\[(\d+)\]/);
  if (turnNodeMatch) {
    const tIdx = Number.parseInt(turnNodeMatch[1], 10);
    const nIdx = Number.parseInt(turnNodeMatch[2], 10);
    return document.adventure.turns[tIdx]?.nodes[nIdx]?.id ?? null;
  }
  const quoted = issue.message.match(/«([^»]+)»/);
  if (quoted) {
    const id = quoted[1];
    if (document.adventure.turns.some((t) => t.nodes.some((n) => n.id === id))) {
      return id;
    }
  }
  return null;
}

export function upsertOutcomeTransition(
  document: AdventureDocumentV2,
  params: {
    fromNodeId: string;
    trigger: TransitionTriggerV2;
    toNodeId: string;
  },
): AdventureDocumentV2 {
  const { fromNodeId, trigger, toNodeId } = params;
  const existingIdx = document.adventure.transitions.findIndex(
    (t) => t.from_node_id === fromNodeId && sameTrigger(t.trigger, trigger),
  );

  if (!toNodeId) {
    if (existingIdx < 0) return document;
    return {
      ...document,
      adventure: {
        ...document.adventure,
        transitions: document.adventure.transitions.filter((_, idx) => idx !== existingIdx),
      },
    };
  }

  if (existingIdx >= 0) {
    return {
      ...document,
      adventure: {
        ...document.adventure,
        transitions: document.adventure.transitions.map((t, idx) =>
          idx === existingIdx ? { ...t, to_node_id: toNodeId } : t,
        ),
      },
    };
  }

  const id = slugifyId("tr", new Set(document.adventure.transitions.map((t) => t.id)));
  return {
    ...document,
    adventure: {
      ...document.adventure,
      transitions: [
        ...document.adventure.transitions,
        { id, from_node_id: fromNodeId, to_node_id: toNodeId, trigger },
      ],
    },
  };
}

export function createNodeAndWireTransition(
  document: AdventureDocumentV2,
  params: {
    fromNodeId: string;
    trigger: TransitionTriggerV2;
    targetTurn: number;
    kind: "scene" | "ending";
    branchId?: string | null;
    shared?: boolean;
    title?: string;
  },
): { document: AdventureDocumentV2; createdNodeId: string } {
  const existingIds = new Set<string>();
  for (const t of document.adventure.turns) {
    for (const n of t.nodes) existingIds.add(n.id);
  }
  const createdNodeId = slugifyId(params.kind === "ending" ? "ending" : "scene", existingIds);
  const title =
    params.title?.trim() ||
    (params.kind === "ending" ? `Финал ${existingIds.size}` : `Сцена ${existingIds.size}`);
  const branchProps = params.shared
    ? { shared: true, branch_id: null }
    : { shared: false, branch_id: params.branchId ?? document.adventure.branches[0]?.id ?? null };
  const defaultLoc = document.world.locations[0]?.id ?? "loc_1";

  const createdNode: StoryNodeV2 =
    params.kind === "ending"
      ? {
          id: createdNodeId,
          kind: "ending",
          title,
          description: "Финальная сцена ветки.",
          ...branchProps,
        }
      : {
          id: createdNodeId,
          kind: "scene",
          title,
          description: "Опишите сцену и вызов для группы.",
          ...branchProps,
          location_ids: [defaultLoc],
          npc_ids: [],
          npc_lines: [],
          clue_ids: [],
          object_ids: [],
          objective: "Определите следующий шаг группы",
          approaches: [],
          fallback: null,
          unmatched: { description: "Заявка не подходит к ситуации.", on_failure: [] },
        };

  const hasTurn = document.adventure.turns.some((t) => t.number === params.targetTurn);
  const nextTurns = hasTurn
    ? document.adventure.turns.map((turn) =>
        turn.number === params.targetTurn
          ? { ...turn, nodes: [...turn.nodes, createdNode] }
          : turn,
      )
    : [
        ...document.adventure.turns,
        { number: params.targetTurn, nodes: [createdNode] },
      ];

  const withNode: AdventureDocumentV2 = {
    ...document,
    adventure: {
      ...document.adventure,
      turns: nextTurns,
    },
  };

  return {
    createdNodeId,
    document: upsertOutcomeTransition(withNode, {
      fromNodeId: params.fromNodeId,
      trigger: params.trigger,
      toNodeId: createdNodeId,
    }),
  };
}

export type ComputedEdgeRoute = {
  transition: TransitionV2;
  pathD: string;
  labelX: number;
  labelY: number;
  isCrossBranch: boolean;
  isFailure: boolean;
  isReady: boolean;
};

export function computeEdgeRoutes(
  transitions: TransitionV2[],
  coords: Map<string, { x: number; y: number; branchId: string | null; shared: boolean }>,
  allNodes: Map<string, { node: StoryNodeV2 }>,
  cardWidth: number,
  cardHeight: number,
): ComputedEdgeRoute[] {
  const pairGroups = new Map<string, TransitionV2[]>();
  for (const tr of transitions) {
    const key = `${tr.from_node_id}=>${tr.to_node_id}`;
    const list = pairGroups.get(key) ?? [];
    list.push(tr);
    pairGroups.set(key, list);
  }

  const routes: ComputedEdgeRoute[] = [];
  for (const tr of transitions) {
    const src = coords.get(tr.from_node_id);
    const dst = coords.get(tr.to_node_id);
    if (!src || !dst) continue;

    const key = `${tr.from_node_id}=>${tr.to_node_id}`;
    const siblings = pairGroups.get(key) ?? [tr];
    const siblingIdx = siblings.indexOf(tr);
    const spreadOffset = (siblingIdx - (siblings.length - 1) / 2) * 14;
    const portOffset = Math.max(
      -cardHeight * 0.34,
      Math.min(cardHeight * 0.34, spreadOffset * 0.65),
    );

    const x1 = src.x + cardWidth;
    const y1 = src.y + cardHeight / 2 + portOffset;
    const x2 = dst.x;
    const y2 = dst.y + cardHeight / 2 + portOffset;
    const dx = Math.min(84, Math.max(20, (x2 - x1) * 0.5));

    const c1y = y1 + spreadOffset * 0.85;
    const c2y = y2 + spreadOffset * 0.85;
    const pathD = `M ${x1} ${y1} C ${x1 + dx} ${c1y}, ${x2 - dx} ${c2y}, ${x2} ${y2}`;

    // Cubic Bezier midpoint at t = 0.5
    const labelX = 0.125 * x1 + 0.375 * (x1 + dx) + 0.375 * (x2 - dx) + 0.125 * x2;
    const labelY = 0.125 * y1 + 0.375 * c1y + 0.375 * c2y + 0.125 * y2;

    const srcNode = allNodes.get(tr.from_node_id)?.node;
    const dstNode = allNodes.get(tr.to_node_id)?.node;
    const isCrossBranch = Boolean(
      srcNode &&
        dstNode &&
        !srcNode.shared &&
        !dstNode.shared &&
        srcNode.branch_id !== dstNode.branch_id,
    );
    const isReady = tr.trigger.kind === "ready";
    const isFailure = tr.trigger.kind === "approach" && tr.trigger.outcome === "failure";

    routes.push({
      transition: tr,
      pathD,
      labelX,
      labelY,
      isCrossBranch,
      isFailure,
      isReady,
    });
  }
  return routes;
}

export function createEmptyAdventureV2(): AdventureDocumentV2 {
  return {
    schema_version: 2,
    world: {
      title: "Новый мир",
      description: "Краткое описание мира приключения.",
      rules: [],
      locations: [
        {
          id: "loc_start",
          title: "Отправная точка",
          description: "Стартовая локация приключения.",
          features: [],
        },
      ],
      passages: [],
      factions: [],
      npcs: [
        {
          id: "npc_guide",
          title: "Проводник",
          description: "Связной, вводящий группу в курс дела.",
          location_id: "loc_start",
          role: "Связной",
          motives: [],
          attitude: 0,
          known_fact_ids: [],
        },
      ],
      objects: [],
      items: [
        {
          id: "item_token",
          title: "Символ успеха",
          description: "Предмет или свидетельство прохождения ключевой задачи.",
          location_id: "loc_start",
          hidden: false,
        },
      ],
    },
    adventure: {
      title: "Новое приключение",
      premise: "Краткая завязка истории.",
      hero_requirements: [],
      pregenerated_heroes: [],
      main_quest_id: "quest_main",
      quests: [
        {
          id: "quest_main",
          title: "Главная цель",
          description: "Дойти до финала истории.",
          task_ids: ["task_main"],
        },
      ],
      tasks: [
        {
          id: "task_main",
          title: "Ключевое испытание",
          description: "Решить главную задачу на первом ходу.",
          stakes: "От выбора зависит развязка.",
          completion: {
            mode: "all",
            predicates: [{ kind: "party_has_item", target_id: "item_token" }],
          },
          routes: [
            {
              id: "route_1",
              title: "Основной путь",
              description: "Пройти первую сцену.",
              steps: [{ node_id: "scene_1", approach_id: "ap_main" }],
            },
          ],
        },
      ],
      facts: [],
      clues: [],
      initial_state: {
        node_id: "opening_0",
        location_id: "loc_start",
        existing_fact_ids: [],
        revealed_clue_ids: [],
        party_item_ids: [],
      },
      branches: [{ id: "branch_main", title: "Основная ветка" }],
      turns: [
        {
          number: 0,
          nodes: [
            {
              id: "opening_0",
              kind: "opening",
              title: "Завязка",
              description: "Группа встречается на стартовой точке.",
              hook: "Проводник просит помощи.",
              team_prompt: "Представьтесь и выберите лидера.",
              guide_npc_id: "npc_guide",
              shared: true,
              branch_id: null,
              location_ids: ["loc_start"],
              npc_ids: ["npc_guide"],
              npc_lines: [{ npc_id: "npc_guide", text: "Время на исходе — пора действовать." }],
            },
          ],
        },
        {
          number: 1,
          nodes: [
            {
              id: "scene_1",
              kind: "scene",
              title: "Первая сцена",
              description: "Перед группой открывается первая задача.",
              shared: false,
              branch_id: "branch_main",
              location_ids: ["loc_start"],
              npc_ids: ["npc_guide"],
              npc_lines: [{ npc_id: "npc_guide", text: "Как вы поступите?" }],
              clue_ids: [],
              object_ids: [],
              objective: "Решите первую задачу сцены.",
              approaches: [
                {
                  id: "ap_main",
                  title: "Договориться",
                  description: "Убедить собеседника аргументами.",
                  location_ids: ["loc_start"],
                  requires: { mode: "all", predicates: [] },
                  check: { trait: "cha", difficulty: 10 },
                  on_success: [{ kind: "give_item", target_id: "item_token" }],
                  on_failure: [],
                },
              ],
              fallback: null,
              unmatched: {
                description: "Действие не срабатывает в этой обстановке.",
                on_failure: [],
              },
            },
          ],
        },
        {
          number: 2,
          nodes: [
            {
              id: "ending_1",
              kind: "ending",
              title: "Финал",
              description: "История приходит к завершению.",
              shared: false,
              branch_id: "branch_main",
            },
          ],
        },
      ],
      transitions: [
        {
          id: "tr_1",
          from_node_id: "opening_0",
          to_node_id: "scene_1",
          trigger: { kind: "ready" },
        },
        {
          id: "tr_2",
          from_node_id: "scene_1",
          to_node_id: "ending_1",
          trigger: { kind: "approach", approach_id: "ap_main", outcome: "success" },
        },
        {
          id: "tr_3",
          from_node_id: "scene_1",
          to_node_id: "ending_1",
          trigger: { kind: "approach", approach_id: "ap_main", outcome: "failure" },
        },
        {
          id: "tr_4",
          from_node_id: "scene_1",
          to_node_id: "ending_1",
          trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" },
        },
      ],
    },
  };
}
