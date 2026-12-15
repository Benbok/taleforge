import { describe, expect, it } from "vitest";
import exampleV2 from "./adventure-v2.example.json";
import type { AdventureDocumentV2 } from "./adventureDocument";
import {
  adventureMermaidMarkdown,
  adventureToMermaid,
  buildMermaidGraph,
  escapeMermaidLabel,
  toMermaidNodeId,
} from "./adventureMermaid";

const doc = exampleV2 as unknown as AdventureDocumentV2;

function allNodeIds(document: AdventureDocumentV2): string[] {
  return document.adventure.turns.flatMap((turn) => turn.nodes.map((node) => node.id));
}

describe("escapeMermaidLabel", () => {
  it("escapes quotes, pipes, hashes and brackets", () => {
    expect(escapeMermaidLabel('Крик "чайки" #1 | a;b <c>')).toBe(
      "Крик #quot;чайки#quot; #35;1 #124; a#59;b #60;c#62;",
    );
  });

  it("does not double-escape the entity it emits", () => {
    expect(escapeMermaidLabel("&")).toBe("#38;");
  });

  it("turns newlines into line breaks", () => {
    expect(escapeMermaidLabel("Строка 1\nСтрока 2")).toBe("Строка 1<br/>Строка 2");
  });
});

describe("toMermaidNodeId", () => {
  it("keeps word characters and dedupes collisions", () => {
    const taken = new Set<string>();
    expect(toMermaidNodeId("n0_arrival", taken)).toBe("n0_arrival");
    expect(toMermaidNodeId("n0-arrival", taken)).toBe("n0_arrival_2");
  });

  it("prefixes ids that start with a digit", () => {
    expect(toMermaidNodeId("1st_scene", new Set())).toBe("n_1st_scene");
  });
});

describe("buildMermaidGraph", () => {
  it("emits one subgraph per turn and a node per story node", () => {
    const graph = buildMermaidGraph(doc);
    for (const turn of doc.adventure.turns) {
      expect(graph.source).toContain(`subgraph tfTurn${turn.number}["Ход ${turn.number}"]`);
    }
    expect(graph.nodeIds.size).toBe(allNodeIds(doc).length);
    expect([...graph.nodeIds.values()].sort()).toEqual(allNodeIds(doc).sort());
    expect(graph.source.startsWith("flowchart TD")).toBe(true);
  });

  it("uses a distinct shape per node kind", () => {
    const graph = buildMermaidGraph(doc);
    const aliasOf = (nodeId: string) =>
      [...graph.nodeIds].find(([, raw]) => raw === nodeId)?.[0] as string;
    const kinds = doc.adventure.turns.flatMap((turn) =>
      turn.nodes.map((node) => ({ id: node.id, kind: node.kind })),
    );
    for (const { id, kind } of kinds) {
      const alias = aliasOf(id);
      if (kind === "ending") expect(graph.source).toContain(`${alias}([`);
      else if (kind === "opening") expect(graph.source).toContain(`${alias}[[`);
      else expect(graph.source).toContain(`${alias}["`);
    }
  });

  it("hides $improvised / $unmatched transitions by default and counts them", () => {
    const implicit = doc.adventure.transitions.filter(
      (transition) =>
        transition.trigger.kind === "approach" &&
        ["$improvised", "$unmatched"].includes(transition.trigger.approach_id),
    );
    const graph = buildMermaidGraph(doc);
    expect(graph.hiddenTransitions).toBe(implicit.length);

    const drawn = doc.adventure.transitions.length - implicit.length;
    const edgeLines = graph.source.split("\n").filter((line) => line.includes(" -->|"));
    expect(edgeLines).toHaveLength(drawn);

    const withImplicit = buildMermaidGraph(doc, { includeImplicitTransitions: true });
    expect(withImplicit.hiddenTransitions).toBe(0);
    expect(
      withImplicit.source.split("\n").filter((line) => line.includes(" -->|")),
    ).toHaveLength(doc.adventure.transitions.length);
  });

  it("labels ready transitions and approach outcomes", () => {
    const source = adventureToMermaid(doc);
    expect(source).toContain('-->|"готово"|');
    expect(source).toMatch(/-->\|"✓ /);
    expect(source).toMatch(/-->\|"✗ /);
  });

  it("declares a class per node kind and per branch", () => {
    const source = adventureToMermaid(doc);
    expect(source).toContain("classDef tfOpening");
    expect(source).toContain("classDef tfScene");
    expect(source).toContain("classDef tfEnding");
    if (doc.adventure.branches.length) expect(source).toContain("classDef tfBranch0");
  });
});

describe("adventureMermaidMarkdown", () => {
  it("wraps the diagram in a mermaid fence with counts", () => {
    const markdown = adventureMermaidMarkdown(doc, {}, { generatedAt: new Date("2026-01-02T00:00:00Z") });
    expect(markdown).toContain("generated: 2026-01-02");
    expect(markdown).toContain("```mermaid");
    expect(markdown).toContain("flowchart TD");
    expect(markdown).toContain(`# ${doc.adventure.title}`);
  });
});
