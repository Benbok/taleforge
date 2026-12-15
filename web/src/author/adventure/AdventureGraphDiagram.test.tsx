import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdventureGraphDiagram from "./AdventureGraphDiagram";
import exampleV2 from "./adventure-v2.example.json";
import type { AdventureDocumentV2 } from "./adventureDocument";

const mermaidRender = vi.fn(async (id: string, _source: string) => ({
  svg: `<svg id="${id}" viewBox="0 0 400 300" xmlns="http://www.w3.org/2000/svg"><g class="node" id="${id}-flowchart-n0_arrival-0"><text>Туман</text></g><g class="node" id="${id}-flowchart-n1_tower_foot-1"><text>Спор</text></g></svg>`,
  bindFunctions: vi.fn(),
}));

vi.mock("mermaid", () => ({
  default: { initialize: vi.fn(), render: (...args: [string, string]) => mermaidRender(...args) },
}));

const doc = exampleV2 as unknown as AdventureDocumentV2;

function zoomLabel(): string {
  return screen.getByTitle("Сбросить масштаб").textContent ?? "";
}

describe("AdventureGraphDiagram", () => {
  beforeEach(() => {
    mermaidRender.mockClear();
  });
  afterEach(() => {
    cleanup();
    document.body.style.overflow = "";
  });

  it("renders the mermaid svg and a zoom readout", async () => {
    render(<AdventureGraphDiagram document={doc} />);
    await waitFor(() => expect(mermaidRender).toHaveBeenCalledTimes(1));
    const host = await screen.findByTestId("adventure-mermaid-host");
    await waitFor(() => expect(host.querySelector("svg")).not.toBeNull());
    expect(zoomLabel()).toMatch(/%$/);
  });

  it("zooms in on a plain wheel over the pane", async () => {
    render(<AdventureGraphDiagram document={doc} />);
    const pane = screen.getByTestId("adventure-mermaid-pane");
    await waitFor(() => expect(screen.getByTestId("adventure-mermaid-host").querySelector("svg")).not.toBeNull());
    const before = Number(zoomLabel().replace("%", ""));
    fireEvent.wheel(pane, { deltaY: -100 });
    await waitFor(() => expect(Number(zoomLabel().replace("%", ""))).toBeGreaterThan(before));
    const after = Number(zoomLabel().replace("%", ""));
    fireEvent.wheel(pane, { deltaY: 100 });
    await waitFor(() => expect(Number(zoomLabel().replace("%", ""))).toBeLessThan(after));
  });

  it("clamps zoom between the configured bounds", async () => {
    render(<AdventureGraphDiagram document={doc} />);
    const pane = screen.getByTestId("adventure-mermaid-pane");
    await waitFor(() => expect(screen.getByTestId("adventure-mermaid-host").querySelector("svg")).not.toBeNull());
    for (let i = 0; i < 40; i += 1) fireEvent.wheel(pane, { deltaY: -100 });
    await waitFor(() => expect(zoomLabel()).toBe("300%"));
    for (let i = 0; i < 80; i += 1) fireEvent.wheel(pane, { deltaY: 100 });
    await waitFor(() => expect(zoomLabel()).toBe("40%"));
  });

  it("expands to a full-screen overlay and closes on Escape", async () => {
    render(<AdventureGraphDiagram document={doc} />);
    const shell = screen.getByTestId("adventure-mermaid-shell");
    expect(shell.dataset.expanded).toBeUndefined();

    fireEvent.click(screen.getByRole("button", { name: "На весь экран" }));
    expect(shell.dataset.expanded).toBe("1");
    expect(shell.className).toContain("fixed inset-0");
    expect(document.body.style.overflow).toBe("hidden");
    expect(screen.getByRole("button", { name: "Свернуть" })).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(shell.dataset.expanded).toBeUndefined();
    expect(document.body.style.overflow).toBe("");
  });

  it("selects a node when its shape is clicked", async () => {
    const onSelectNode = vi.fn();
    render(<AdventureGraphDiagram document={doc} onSelectNode={onSelectNode} />);
    const host = screen.getByTestId("adventure-mermaid-host");
    await waitFor(() => expect(host.querySelector("svg")).not.toBeNull());
    const node = host.querySelector('g.node[id*="n1_tower_foot"]');
    expect(node).not.toBeNull();
    fireEvent.click(node as Element);
    expect(onSelectNode).toHaveBeenCalledWith("n1_tower_foot");
  });
});
