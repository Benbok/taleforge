import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import type { AdventureDocumentV2 } from "./adventureDocument";
import { adventureMermaidMarkdown, buildMermaidGraph } from "./adventureMermaid";

type MermaidRenderResult = { svg: string; bindFunctions?: (element: Element) => void };
type MermaidApi = {
  initialize: (config: Record<string, unknown>) => void;
  render: (id: string, source: string) => Promise<MermaidRenderResult>;
};

// Mermaid is ~1.5 MB of JS and touches the DOM at import time: load it only
// when the diagram is actually opened, and initialise it exactly once.
let mermaidLoader: Promise<MermaidApi> | null = null;
let renderSeq = 0;

function loadMermaid(): Promise<MermaidApi> {
  if (!mermaidLoader) {
    mermaidLoader = import("mermaid").then((mod) => {
      const api = ((mod as { default?: MermaidApi }).default ?? (mod as unknown as MermaidApi)) as MermaidApi;
      api.initialize({
        startOnLoad: false,
        theme: "dark",
        securityLevel: "strict",
        fontFamily: "inherit",
        flowchart: { htmlLabels: true, curve: "basis", nodeSpacing: 26, rankSpacing: 46, padding: 8 },
        themeVariables: {
          background: "transparent",
          primaryColor: "#1b1f24",
          primaryTextColor: "#e6edf3",
          primaryBorderColor: "#5a6470",
          lineColor: "#8b96a5",
          fontSize: "14px",
          edgeLabelBackground: "#0f1216",
        },
      });
      return api;
    });
  }
  return mermaidLoader;
}

const ZOOM_MIN = 0.4;
const ZOOM_MAX = 3;
const ZOOM_STEP = 0.15;
const WHEEL_FACTOR = 1.12;

function downloadText(filename: string, text: string) {
  const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = window.document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

function fileSlug(title: string): string {
  const ascii = title
    .replace(/[^\p{L}\p{N}]+/gu, "-")
    .replace(/^-+|-+$/g, "")
    .toLowerCase();
  return ascii || "adventure";
}

function clampZoom(value: number): number {
  return Number(Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, value)).toFixed(3));
}

export default function AdventureGraphDiagram({
  document: adventureDocument,
  onSelectNode,
  selectedNodeId,
}: {
  document: AdventureDocumentV2;
  onSelectNode?: (nodeId: string) => void;
  selectedNodeId?: string;
}) {
  const [includeImplicit, setIncludeImplicit] = useState(false);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<string>("");
  const [zoom, setZoom] = useState(1);
  const [natural, setNatural] = useState<{ width: number; height: number } | null>(null);
  const [expanded, setExpanded] = useState(false);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const nodeIdsRef = useRef<Map<string, string>>(new Map());
  const dragRef = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const fittedRef = useRef(false);
  const zoomRef = useRef(1);
  const naturalRef = useRef<{ width: number; height: number } | null>(null);
  const pendingScrollRef = useRef<{
    anchorX: number;
    anchorY: number;
    contentX: number;
    contentY: number;
  } | null>(null);
  const pendingTargetRef = useRef<number | null>(null);
  const pendingAnchorRef = useRef<{ x: number; y: number } | null>(null);
  const frameRef = useRef<number | null>(null);
  zoomRef.current = zoom;
  naturalRef.current = natural;

  useEffect(
    () => () => {
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    },
    [],
  );

  const graph = useMemo(
    () => buildMermaidGraph(adventureDocument, { includeImplicitTransitions: includeImplicit }),
    [adventureDocument, includeImplicit],
  );
  const graphRef = useRef(graph);
  graphRef.current = graph;
  // Only re-render mermaid when the diagram text actually changes, not on every
  // keystroke in the inspector (the whole document object is replaced there).
  const source = graph.source;
  const nodeCount = graph.nodeIds.size;
  const hidden = graph.hiddenTransitions;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let cancelled = false;
    setStatus("loading");
    setError("");
    const renderId = `tfAdventureGraph${(renderSeq += 1)}`;

    loadMermaid()
      .then((mermaid) => mermaid.render(renderId, source))
      .then(({ svg, bindFunctions }) => {
        if (cancelled) return;
        host.innerHTML = svg;
        bindFunctions?.(host);
        nodeIdsRef.current = graphRef.current.nodeIds;
        const svgEl = host.querySelector("svg");
        let viewWidth = 0;
        if (svgEl instanceof SVGSVGElement) {
          // mermaid emits width="100%" + max-width, which collapses inside a
          // content-sized wrapper. Pin the intrinsic viewBox size instead so the
          // zoom transform scales a real box.
          const viewBox = (svgEl.getAttribute("viewBox") ?? "").split(/[\s,]+/).map(Number);
          viewWidth = Math.round(viewBox[2] ?? 0);
          const viewHeight = Math.round(viewBox[3] ?? 0);
          if (viewWidth > 0 && viewHeight > 0) {
            svgEl.setAttribute("width", String(viewWidth));
            svgEl.setAttribute("height", String(viewHeight));
            svgEl.style.width = `${viewWidth}px`;
            svgEl.style.height = `${viewHeight}px`;
            setNatural({ width: viewWidth, height: viewHeight });
          }
          svgEl.style.maxWidth = "none";
          svgEl.style.background = "transparent";
        }
        for (const node of host.querySelectorAll<SVGGElement>("g.node")) {
          node.style.cursor = "pointer";
          node.setAttribute("role", "button");
          node.setAttribute("tabindex", "0");
        }
        setStatus("ready");
        if (!fittedRef.current && viewWidth > 0) {
          fittedRef.current = true;
          const pane = scrollRef.current;
          if (pane) {
            // Fit the first view to the pane, but never shrink text below ~0.6:
            // a tiny diagram is worse than a scrollbar.
            setZoom(clampZoom(Math.min(1, Math.max(0.6, (pane.clientWidth - 20) / viewWidth))));
          }
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        window.document.getElementById(`d${renderId}`)?.remove();
        host.innerHTML = "";
        setError(err instanceof Error ? err.message : String(err));
        setStatus("error");
      });

    return () => {
      cancelled = true;
    };
  }, [source]);

  const handleClick = useCallback(
    (event: ReactMouseEvent<HTMLDivElement>) => {
      if (!onSelectNode) return;
      const target = event.target as Element | null;
      const group = target?.closest?.("g.node");
      if (!group) return;
      const match = /-flowchart-(.+?)-\d+$/.exec(group.id);
      const rawId = match ? nodeIdsRef.current.get(match[1]) : undefined;
      if (rawId) onSelectNode(rawId);
    },
    [onSelectNode],
  );

  /**
   * Zoom keeping the content under `anchor` (pane-local px) in place.
   * The scroll correction is stashed and applied in a layout effect, i.e. in
   * the same frame as the new scale — doing it one frame later produced a
   * visible jump/flash on every wheel notch.
   */
  const applyZoom = useCallback((next: number, anchor?: { x: number; y: number }) => {
    const pane = scrollRef.current;
    const from = zoomRef.current;
    const target = clampZoom(next);
    if (target === from) return;
    if (pane) {
      const anchorX = anchor?.x ?? pane.clientWidth / 2;
      const anchorY = anchor?.y ?? pane.clientHeight / 2;
      pendingScrollRef.current = {
        anchorX,
        anchorY,
        contentX: (pane.scrollLeft + anchorX) / from,
        contentY: (pane.scrollTop + anchorY) / from,
      };
    }
    setZoom(target);
  }, []);

  // Runs before paint, so the scaled content never shows an un-anchored frame.
  useLayoutEffect(() => {
    const pane = scrollRef.current;
    const pending = pendingScrollRef.current;
    pendingScrollRef.current = null;
    if (!pane || !pending) return;
    pane.scrollLeft = pending.contentX * zoom - pending.anchorX;
    pane.scrollTop = pending.contentY * zoom - pending.anchorY;
  }, [zoom]);

  /**
   * Wheel bursts arrive many times per frame; coalesce them into one zoom step
   * per animation frame instead of re-rendering on every event.
   */
  const scheduleZoomStep = useCallback(
    (factor: number, anchor?: { x: number; y: number }) => {
      pendingTargetRef.current = clampZoom((pendingTargetRef.current ?? zoomRef.current) * factor);
      if (anchor) pendingAnchorRef.current = anchor;
      if (frameRef.current !== null) return;
      frameRef.current = requestAnimationFrame(() => {
        frameRef.current = null;
        const target = pendingTargetRef.current;
        const anchorPos = pendingAnchorRef.current ?? undefined;
        pendingTargetRef.current = null;
        pendingAnchorRef.current = null;
        if (target !== null) applyZoom(target, anchorPos);
      });
    },
    [applyZoom],
  );

  const changeZoom = useCallback((delta: number) => applyZoom(zoomRef.current + delta), [applyZoom]);

  const fitToWidth = useCallback(() => {
    const pane = scrollRef.current;
    const size = naturalRef.current;
    if (!pane || !size) return;
    applyZoom(Math.min(1, Math.max(ZOOM_MIN, (pane.clientWidth - 20) / size.width)));
  }, [applyZoom]);

  // Plain wheel zooms around the cursor; dragging pans. The scaled wrapper
  // carries real layout size, so the pane gets working scrollbars.
  useEffect(() => {
    const pane = scrollRef.current;
    if (!pane) return;
    const onWheel = (event: WheelEvent) => {
      if (event.deltaY === 0) return;
      event.preventDefault();
      const rect = pane.getBoundingClientRect();
      // Scale per notch regardless of wheel granularity, and damp big steps.
      const notches = Math.min(3, Math.abs(event.deltaY) / 100) || 1;
      const step = WHEEL_FACTOR ** notches;
      const factor = event.deltaY < 0 ? step : 1 / step;
      scheduleZoomStep(factor, {
        x: event.clientX - rect.left,
        y: event.clientY - rect.top,
      });
    };
    pane.addEventListener("wheel", onWheel, { passive: false });
    return () => pane.removeEventListener("wheel", onWheel);
  }, [scheduleZoomStep]);

  // Full screen: Esc closes, page scroll is locked, the view refits once.
  useEffect(() => {
    if (!expanded) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setExpanded(false);
    };
    window.addEventListener("keydown", onKeyDown);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const frame = requestAnimationFrame(() => fitToWidth());
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      cancelAnimationFrame(frame);
    };
  }, [expanded, fitToWidth]);

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    const pane = scrollRef.current;
    if (!pane || event.button !== 0) return;
    dragRef.current = { x: event.clientX, y: event.clientY, left: pane.scrollLeft, top: pane.scrollTop };
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const pane = scrollRef.current;
    const drag = dragRef.current;
    if (!pane || !drag) return;
    pane.scrollLeft = drag.left - (event.clientX - drag.x);
    pane.scrollTop = drag.top - (event.clientY - drag.y);
  };
  const endDrag = () => {
    dragRef.current = null;
  };

  const selectedAlias = useMemo(() => {
    if (!selectedNodeId) return "";
    for (const [alias, rawId] of graph.nodeIds) if (rawId === selectedNodeId) return alias;
    return "";
  }, [graph.nodeIds, selectedNodeId]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    for (const node of host.querySelectorAll<SVGGElement>("g.node")) {
      const match = /-flowchart-(.+?)-\d+$/.exec(node.id);
      const isSelected = Boolean(selectedAlias) && match?.[1] === selectedAlias;
      // Stroke highlight instead of a CSS filter: filters force a re-raster of
      // the whole node on every zoom step, which is what made zooming flicker.
      const shape = node.querySelector("rect, polygon, path, circle, ellipse");
      if (shape instanceof SVGElement) {
        shape.style.stroke = isSelected ? "#6fd1c9" : "";
        shape.style.strokeWidth = isSelected ? "2.5px" : "";
      }
      node.dataset.selected = isSelected ? "1" : "";
    }
  }, [selectedAlias, status]);

  return (
    <div
      className={
        expanded
          ? "fixed inset-0 z-50 flex min-h-0 flex-col gap-2 overflow-hidden bg-surface p-3"
          : "grid min-w-0 gap-2"
      }
      data-testid="adventure-mermaid-shell"
      data-expanded={expanded ? "1" : undefined}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1 rounded-lg border border-line bg-raised px-1 py-0.5">
            <button
              type="button"
              onClick={() => changeZoom(-ZOOM_STEP)}
              className="px-1.5 text-sm text-ink-2 hover:text-ink"
              aria-label="Уменьшить масштаб схемы"
            >
              −
            </button>
            <button
              type="button"
              onClick={() => setZoom(1)}
              className="min-w-11 px-1 text-ink-2 hover:text-ink"
              title="Сбросить масштаб"
            >
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              onClick={() => changeZoom(ZOOM_STEP)}
              className="px-1.5 text-sm text-ink-2 hover:text-ink"
              aria-label="Увеличить масштаб схемы"
            >
              +
            </button>
          </div>
          <button
            type="button"
            onClick={fitToWidth}
            className="btn px-2 py-1 text-xs"
            title="Вписать схему по ширине панели"
          >
            По ширине
          </button>
          <label className="flex items-center gap-1.5 text-muted">
            <input
              type="checkbox"
              checked={includeImplicit}
              onChange={(event) => setIncludeImplicit(event.target.checked)}
            />
            служебные переходы ({hidden || "нет"})
          </label>
          <span className="text-muted">
            узлов: {nodeCount} · переходов: {graph.nodeIds.size ? adventureDocument.adventure.transitions.length - hidden : 0}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => {
              fittedRef.current = true;
              setExpanded((value) => !value);
            }}
            className="btn px-2.5 py-1 text-xs"
            aria-pressed={expanded}
            title={expanded ? "Свернуть схему (Esc)" : "Открыть схему на весь экран"}
          >
            {expanded ? "Свернуть" : "На весь экран"}
          </button>
          <button
            type="button"
            onClick={() =>
              downloadText(
                `${fileSlug(adventureDocument.adventure.title)}.md`,
                adventureMermaidMarkdown(adventureDocument, { includeImplicitTransitions: includeImplicit }),
              )
            }
            className="btn px-2.5 py-1 text-xs"
            title="Скачать markdown с mermaid-схемой для Obsidian или docs/"
          >
            Скачать .md
          </button>
        </div>
      </div>

      <div
        ref={scrollRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerLeave={endDrag}
        style={{
          maxHeight: expanded ? "none" : "70vh",
          // Keep the scrollbar gutter and opt out of scroll anchoring, otherwise
          // the browser re-anchors on every resize and fights our own scroll set.
          scrollbarGutter: "stable",
          overflowAnchor: "none",
        }}
        className={`relative min-h-40 cursor-grab overflow-auto rounded-xl border border-line bg-surface/40 p-2 active:cursor-grabbing ${
          expanded ? "min-h-0 flex-1" : ""
        }`}
        data-testid="adventure-mermaid-pane"
      >
        {status === "loading" && <p className="p-3 text-xs text-muted">Готовлю схему…</p>}
        {status === "error" && (
          <p className="p-3 text-xs text-bad">
            Mermaid не смог построить схему: {error || "неизвестная ошибка"}
          </p>
        )}
        {/* The wrapper carries the scaled layout size so the pane really scrolls. */}
        <div
          style={{
            position: "relative",
            width: natural ? natural.width * zoom : undefined,
            height: natural ? natural.height * zoom : undefined,
          }}
        >
          <div
            ref={hostRef}
            onClick={handleClick}
            data-testid="adventure-mermaid-host"
            style={{
              position: "absolute",
              top: 0,
              left: 0,
              transform: `translateZ(0) scale(${zoom})`,
              transformOrigin: "top left",
              willChange: "transform",
              backfaceVisibility: "hidden",
            }}
          />
        </div>
      </div>

      <p className="text-[11px] text-muted">
        Схема строится из тех же узлов и переходов, что и редактор. Клик по узлу выбирает сцену в инспекторе.
        Колесо — масштаб, перетаскивание — прокрутка{expanded ? ", Esc — свернуть" : ""}.
      </p>
    </div>
  );
}
