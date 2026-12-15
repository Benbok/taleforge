import type { AdventureDocumentV2, StoryNodeV2, TransitionV2 } from "./adventureDocument";

/** Approach ids the runtime adds automatically; they swamp the diagram by default. */
export const IMPLICIT_APPROACH_IDS = new Set(["$improvised", "$unmatched"]);

export type MermaidGraphOptions = {
  /** Also draw `$improvised` / `$unmatched` transitions (off by default). */
  includeImplicitTransitions?: boolean;
};

export type MermaidGraph = {
  /** `flowchart TD` source, safe to paste into Obsidian / GitHub. */
  source: string;
  /** mermaid node id (DOM-safe) -> adventure node id */
  nodeIds: Map<string, string>;
  /** how many transitions were hidden as implicit */
  hiddenTransitions: number;
};

const KIND_CLASS: Record<StoryNodeV2["kind"], string> = {
  opening: "tfOpening",
  scene: "tfScene",
  ending: "tfEnding",
};

const KIND_LABEL: Record<StoryNodeV2["kind"], string> = {
  opening: "Завязка",
  scene: "Сцена",
  ending: "Финал",
};

// Stroke-only accents so they layer on top of the fill set by the node kind.
const BRANCH_STROKES = ["#4ea3a0", "#b45c7a", "#c2a03b", "#7b8cd1", "#8fb15a", "#c25e3b"];

const LABEL_ENTITIES: Record<string, string> = {
  "&": "#38;",
  '"': "#quot;",
  "#": "#35;",
  "|": "#124;",
  ";": "#59;",
  "<": "#60;",
  ">": "#62;",
};

/**
 * Mermaid labels are parsed through an HTML-ish lexer: quotes, pipes and
 * angle brackets must be entity-escaped or the parser throws. Single pass so
 * the `#` of an emitted entity is never escaped twice.
 */
export function escapeMermaidLabel(raw: string): string {
  return String(raw ?? "")
    .replace(/\r?\n/g, "\u0000")
    .replace(/[&"#|;<>]/g, (ch) => LABEL_ENTITIES[ch])
    .replace(/\u0000/g, "<br/>");
}

/** Mermaid ids: ASCII word chars only, unique within the diagram. */
export function toMermaidNodeId(rawId: string, taken: Set<string>): string {
  const base = rawId.replace(/[^A-Za-z0-9_]/g, "_") || "node";
  const prefixed = /^[0-9]/.test(base) ? `n_${base}` : base;
  if (!taken.has(prefixed)) {
    taken.add(prefixed);
    return prefixed;
  }
  let i = 2;
  while (taken.has(`${prefixed}_${i}`)) i += 1;
  const unique = `${prefixed}_${i}`;
  taken.add(unique);
  return unique;
}

function approachTitle(node: StoryNodeV2 | undefined, approachId: string): string {
  if (node && node.kind === "scene") {
    const found = node.approaches.find((a) => a.id === approachId);
    if (found) return found.title;
  }
  return approachId;
}

function edgeLabel(trigger: TransitionV2["trigger"], from: StoryNodeV2 | undefined): string {
  if (trigger.kind === "ready") return "готово";
  const mark = trigger.outcome === "success" ? "✓" : "✗";
  return `${mark} ${approachTitle(from, trigger.approach_id)}`;
}

function nodeShapeLine(mermaidId: string, node: StoryNodeV2): string {
  const label = escapeMermaidLabel(node.title || node.id);
  switch (node.kind) {
    case "opening":
      return `    ${mermaidId}[["${label}"]]`;
    case "ending":
      return `    ${mermaidId}(["${label}"])`;
    default:
      return `    ${mermaidId}["${label}"]`;
  }
}

/**
 * Adventure v2 document -> mermaid flowchart.
 * One `subgraph` per turn (that is the plot timeline), node shape by kind,
 * edge label from the transition trigger.
 */
export function buildMermaidGraph(
  document: AdventureDocumentV2,
  options: MermaidGraphOptions = {},
): MermaidGraph {
  const { adventure } = document;
  const includeImplicit = options.includeImplicitTransitions ?? false;
  const taken = new Set<string>();
  const nodeIds = new Map<string, string>();
  const nodeById = new Map<string, { node: StoryNodeV2; turn: number }>();

  for (const turn of adventure.turns ?? []) {
    for (const node of turn.nodes ?? []) {
      nodeById.set(node.id, { node, turn: turn.number });
      nodeIds.set(toMermaidNodeId(node.id, taken), node.id);
    }
  }
  const mermaidIdOf = new Map<string, string>();
  for (const [mermaidId, rawId] of nodeIds) mermaidIdOf.set(rawId, mermaidId);

  const lines: string[] = ["flowchart TD", "  %% TaleForge adventure-v2 — граф сюжета"];

  for (const turn of adventure.turns ?? []) {
    lines.push(`  subgraph tfTurn${turn.number}["Ход ${turn.number}"]`);
    lines.push("    direction LR");
    for (const node of turn.nodes ?? []) {
      const mermaidId = mermaidIdOf.get(node.id);
      if (!mermaidId) continue;
      lines.push(nodeShapeLine(mermaidId, node));
    }
    lines.push("  end");
  }

  let hiddenTransitions = 0;
  for (const transition of adventure.transitions ?? []) {
    const from = nodeById.get(transition.from_node_id);
    const to = nodeById.get(transition.to_node_id);
    if (!from || !to) continue;
    if (
      !includeImplicit &&
      transition.trigger.kind === "approach" &&
      IMPLICIT_APPROACH_IDS.has(transition.trigger.approach_id)
    ) {
      hiddenTransitions += 1;
      continue;
    }
    const fromId = mermaidIdOf.get(transition.from_node_id);
    const toId = mermaidIdOf.get(transition.to_node_id);
    if (!fromId || !toId) continue;
    const label = escapeMermaidLabel(edgeLabel(transition.trigger, from.node));
    lines.push(`  ${fromId} -->|"${label}"| ${toId}`);
  }

  lines.push(
    `  classDef ${KIND_CLASS.opening} fill:#1f3b3a,stroke:#4ea3a0,color:#e6f2f1`,
    `  classDef ${KIND_CLASS.scene} fill:#1b1f24,stroke:#5a6470,color:#e6edf3`,
    `  classDef ${KIND_CLASS.ending} fill:#3a2430,stroke:#b45c7a,color:#f7e6ee`,
  );

  const branches = adventure.branches ?? [];
  const branchClass = new Map<string, string>();
  branches.forEach((branch, index) => {
    const className = `tfBranch${index}`;
    branchClass.set(branch.id, className);
    const stroke = BRANCH_STROKES[index % BRANCH_STROKES.length];
    lines.push(`  classDef ${className} stroke:${stroke},stroke-width:2px`);
  });

  const byKind = new Map<StoryNodeV2["kind"], string[]>();
  const byBranch = new Map<string, string[]>();
  for (const { node } of nodeById.values()) {
    const mermaidId = mermaidIdOf.get(node.id);
    if (!mermaidId) continue;
    byKind.set(node.kind, [...(byKind.get(node.kind) ?? []), mermaidId]);
    if (node.branch_id) {
      byBranch.set(node.branch_id, [...(byBranch.get(node.branch_id) ?? []), mermaidId]);
    }
  }
  for (const kind of ["opening", "scene", "ending"] as const) {
    const ids = byKind.get(kind);
    if (ids?.length) lines.push(`  class ${ids.join(",")} ${KIND_CLASS[kind]}`);
  }
  for (const [branchId, ids] of byBranch) {
    const className = branchClass.get(branchId);
    if (className && ids.length) lines.push(`  class ${ids.join(",")} ${className}`);
  }

  return { source: lines.join("\n"), nodeIds, hiddenTransitions };
}

export function adventureToMermaid(
  document: AdventureDocumentV2,
  options: MermaidGraphOptions = {},
): string {
  return buildMermaidGraph(document, options).source;
}

/** Markdown wrapper used by the "export to docs / Obsidian" button. */
export function adventureMermaidMarkdown(
  document: AdventureDocumentV2,
  options: MermaidGraphOptions = {},
  meta: { generatedAt?: Date } = {},
): string {
  const { adventure, world } = document;
  const graph = buildMermaidGraph(document, options);
  const stamp = (meta.generatedAt ?? new Date()).toISOString().slice(0, 10);
  const kinds = new Map<StoryNodeV2["kind"], number>();
  for (const turn of adventure.turns ?? []) {
    for (const node of turn.nodes ?? []) kinds.set(node.kind, (kinds.get(node.kind) ?? 0) + 1);
  }
  return [
    "---",
    `title: ${adventure.title}`,
    `world: ${world?.title ?? ""}`,
    `generated: ${stamp}`,
    "---",
    "",
    `# ${adventure.title}`,
    "",
    adventure.premise ? `${adventure.premise}` : "",
    "",
    `Узлов: ${graph.nodeIds.size} · Ходов: ${adventure.turns?.length ?? 0} · Переходов: ${adventure.transitions?.length ?? 0}${
      graph.hiddenTransitions
        ? ` (на схеме ${(adventure.transitions?.length ?? 0) - graph.hiddenTransitions}, служебные $improvised/$unmatched скрыты)`
        : ""
    }`,
    `Завязка: ${kinds.get("opening") ?? 0} · Сцены: ${kinds.get("scene") ?? 0} · Финалы: ${kinds.get("ending") ?? 0}`,
    "",
    "```mermaid",
    graph.source,
    "```",
    "",
  ]
    .filter((line, index, arr) => !(line === "" && arr[index - 1] === ""))
    .join("\n");
}

export { KIND_LABEL };
