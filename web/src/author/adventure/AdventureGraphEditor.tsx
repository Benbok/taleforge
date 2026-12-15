import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { ProposalWorkspace } from "../../lib/authoring";
import type { SchemaIssue } from "../../lib/jsonCheck";
import {
  validateAdventureDocument,
  validateAdventureStructure,
  type AdventureDocumentV2,
  type ApproachV2,
  type StoryNodeV2,
  type TransitionTriggerV2,
  type TransitionV2,
} from "./adventureDocument";
import {
  computeEdgeRoutes,
  countMissingOutputs,
  createNodeAndWireTransition,
  parseMissingTransitionIssue,
  resolveIssueNodeId,
  slugifyId,
  sortNodesForDisplay,
  triggerActionName,
  triggerLabel,
  upsertOutcomeTransition,
} from "./adventureGraphHelpers";
import { assistantSourceKey, type AssistantSourceRef } from "./assistantSource";
import AdventureAssistantPanel, {
  STALE_PROPOSAL_MESSAGE,
  adventureAssistantThreadKey,
  isProposalStale,
  useAdventureAssistantStore,
  type ApplyAssistantDocumentMeta,
  type ApplyAssistantDocumentResult,
  type AssistantContextSnapshot,
} from "./AdventureAssistantPanel";
import AdventureGraphDiagram from "./AdventureGraphDiagram";
import AdventureJsonEditor from "./AdventureJsonEditor";
import type { AdventureJsonDrafts, JsonEditScope } from "./adventureJsonEdit";
import type { GraphEditAnswersByNode } from "./graphEditDecisions";
import { useSession } from "../../stores/session";
import {
  ConditionEditor,
  EffectsEditor,
  OutcomeSlot,
  WorldQuickPanel,
} from "./AdventureGraphSubpanels";

const TRAITS = [
  { id: "str", label: "Сила (str)" },
  { id: "dex", label: "Ловкость (dex)" },
  { id: "con", label: "Телосложение (con)" },
  { id: "int", label: "Интеллект (int)" },
  { id: "wis", label: "Мудрость (wis)" },
  { id: "cha", label: "Харизма (cha)" },
] as const;

const KIND_LABELS: Record<StoryNodeV2["kind"], string> = {
  opening: "Завязка",
  scene: "Сцена",
  ending: "Финал",
};

const KIND_STYLES: Record<StoryNodeV2["kind"], string> = {
  opening: "border-patina/60 bg-patina/10",
  scene: "border-line bg-raised",
  ending: "border-accent/60 bg-accent/10",
};

type ToolPanel = "none" | "branches" | "add_node" | "add_edge" | "world";
type SceneTab = "basic" | "approaches" | "npcs" | "json";
type GraphView = "cards" | "diagram";

export default function AdventureGraphEditor({
  document,
  onChange,
  preview = false,
  assistantSource,
  historyDocId,
  jsonDraftState,
  graphEditAnswersState,
  playtest,
}: {
  document: AdventureDocumentV2;
  onChange: (next: AdventureDocumentV2) => void;
  preview?: boolean;
  assistantSource?: AssistantSourceRef;
  historyDocId?: string;
  jsonDraftState?: { drafts: AdventureJsonDrafts; onChange: (drafts: AdventureJsonDrafts) => void };
  graphEditAnswersState?: {
    answersByNode: GraphEditAnswersByNode;
    onChange: (next: GraphEditAnswersByNode) => void;
  };
  playtest?: { start: (node: StoryNodeV2) => void; busy: boolean; panel: ReactNode };
}) {
  const { world, adventure } = document;
  const issues = useMemo(() => validateAdventureDocument(document), [document]);
  const authorId = useSession((s) => s.user?.id ?? "anon");
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [assistantOpenSignal, setAssistantOpenSignal] = useState(0);
  const [assistantRequest, setAssistantRequest] = useState<{ id: number; text: string } | null>(null);
  const nextAssistantRequestIdRef = useRef(1);
  const assistantButtonRef = useRef<HTMLButtonElement>(null);

  // Undo / Redo history scoped to local editor mutations
  const historyRef = useRef<{
    past: AdventureDocumentV2[];
    future: AdventureDocumentV2[];
    lastEmitted: AdventureDocumentV2 | null;
  }>({ past: [], future: [], lastEmitted: null });
  const [, bumpHistoryTick] = useState(0);

  if (
    historyRef.current.lastEmitted !== null &&
    historyRef.current.lastEmitted !== document
  ) {
    // External document swap (e.g., reset or restore revision)
    historyRef.current.past = [];
    historyRef.current.future = [];
    historyRef.current.lastEmitted = null;
  }

  function commitChange(next: AdventureDocumentV2) {
    if (next === document) return;
    historyRef.current.past = [...historyRef.current.past.slice(-39), document];
    historyRef.current.future = [];
    historyRef.current.lastEmitted = next;
    bumpHistoryTick((t) => t + 1);
    onChange(next);
  }

  function handleUndo() {
    const prev = historyRef.current.past.at(-1);
    if (!prev) return;
    historyRef.current.past = historyRef.current.past.slice(0, -1);
    historyRef.current.future = [document, ...historyRef.current.future.slice(0, 39)];
    historyRef.current.lastEmitted = prev;
    bumpHistoryTick((t) => t + 1);
    onChange(prev);
  }

  function handleRedo() {
    const next = historyRef.current.future[0];
    if (!next) return;
    historyRef.current.future = historyRef.current.future.slice(1);
    historyRef.current.past = [...historyRef.current.past.slice(-39), document];
    historyRef.current.lastEmitted = next;
    bumpHistoryTick((t) => t + 1);
    onChange(next);
  }

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) handleRedo();
        else handleUndo();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const allNodes = useMemo(() => {
    const map = new Map<string, { node: StoryNodeV2; turnNumber: number; rowIndex: number }>();
    adventure.turns.forEach((turn) => {
      turn.nodes.forEach((node, rowIndex) => {
        map.set(node.id, { node, turnNumber: turn.number, rowIndex });
      });
    });
    return map;
  }, [adventure.turns]);

  const branchTitles = useMemo(
    () => new Map(adventure.branches.map((b) => [b.id, b.title])),
    [adventure.branches],
  );
  const npcTitles = useMemo(() => new Map(world.npcs.map((n) => [n.id, n.title])), [world.npcs]);

  const defaultNodeId = adventure.turns[0]?.nodes[0]?.id ?? "";
  const [selectedNodeId, setSelectedNodeId] = useState<string>(defaultNodeId);
  const [selectedTransitionId, setSelectedTransitionId] = useState<string>("");
  const [hoveredTransitionId, setHoveredTransitionId] = useState<string>("");
  const [activeTool, setActiveTool] = useState<ToolPanel>("none");
  const [graphView, setGraphView] = useState<GraphView>("cards");
  const [cardsExpanded, setCardsExpanded] = useState(false);
  const cardsDialogRef = useRef<HTMLDialogElement>(null);
  const expandCardsRef = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const dialog = cardsDialogRef.current;
    if (!cardsExpanded || !dialog) return;
    const { style } = window.document.body;
    const previousOverflow = style.overflow;
    dialog.showModal();
    style.overflow = "hidden";
    return () => {
      if (dialog.open) dialog.close();
      style.overflow = previousOverflow;
      expandCardsRef.current?.focus({ preventScroll: true });
    };
  }, [cardsExpanded]);
  const [sceneTab, setSceneTab] = useState<SceneTab>("basic");
  const [jsonScope, setJsonScope] = useState<JsonEditScope>("node");
  const [localJsonDrafts, setLocalJsonDrafts] = useState<AdventureJsonDrafts>({ nodes: [] });
  const jsonDrafts = jsonDraftState?.drafts ?? localJsonDrafts;
  const changeJsonDrafts = jsonDraftState?.onChange ?? setLocalJsonDrafts;
  const [localGraphEditAnswers, setLocalGraphEditAnswers] = useState<GraphEditAnswersByNode>({});
  const graphEditAnswersByNode = graphEditAnswersState?.answersByNode ?? localGraphEditAnswers;
  const changeGraphEditAnswersByNode = graphEditAnswersState?.onChange ?? setLocalGraphEditAnswers;
  const missingNodeDrafts = jsonDrafts.nodes.filter(({ id }) => !allNodes.has(id));
  const [editingMeta, setEditingMeta] = useState(false);
  const [deleteWarning, setDeleteWarning] = useState<string | null>(null);
  const [outlineFilter, setOutlineFilter] = useState<"all" | "errors">("all");

  const [newBranchTitle, setNewBranchTitle] = useState("");
  const [newNodeTurn, setNewNodeTurn] = useState<number>(adventure.turns[1]?.number ?? 1);
  const [newNodeKind, setNewNodeKind] = useState<"scene" | "ending">("scene");
  const [newNodeBranch, setNewNodeBranch] = useState<string>(adventure.branches[0]?.id ?? "__shared__");
  const [newNodeTitle, setNewNodeTitle] = useState("");

  const [newTrFrom, setNewTrFrom] = useState<string>(defaultNodeId);
  const [newTrTo, setNewTrTo] = useState<string>(adventure.turns[1]?.nodes[0]?.id ?? "");
  const [newTrApproach, setNewTrApproach] = useState<string>("ready");
  const [newTrOutcome, setNewTrOutcome] = useState<"success" | "failure">("success");

  const activeNodeInfo = allNodes.get(selectedNodeId) ?? allNodes.get(defaultNodeId);
  const activeNode = activeNodeInfo?.node ?? null;
  const playtestBlocked = issues.length > 0 ? "Исправьте ошибки графа перед симуляцией."
    : jsonDrafts.document || jsonDrafts.nodes.some(({ id }) => id === activeNode?.id)
      ? "Примените или сбросьте черновик JSON перед симуляцией." : null;
  // У начала и финала нет разделов подходов и NPC: вкладка возвращается к полям.
  const activeTab: SceneTab =
    activeNode?.kind === "scene" || sceneTab === "json" ? sceneTab : "basic";
  const activeTransition = adventure.transitions.find((t) => t.id === selectedTransitionId) ?? null;

  // Наблюдение контекста Помощника ИИ живёт здесь, на уровне всего редактора:
  // панель можно закрыть, переключать вкладки и узлы, а токен контекста должен
  // монотонно расти на протяжении всего экрана графа.
  const observedNodeId = activeNode?.id ?? "";
  const observedHistoryDocId = historyDocId ?? "local-preview";
  const observedSource = useMemo<AssistantSourceRef>(
    () => assistantSource ?? { kind: "preview" },
    [assistantSource],
  );
  const observedSourceKey = assistantSourceKey(observedSource);
  const observedPanelKey = activeTransition ? `transition:${activeTransition.id}` : null;
  const observedThreadKey = adventureAssistantThreadKey(authorId, observedHistoryDocId);

  function resolveWorkspace(
    draftsState: AdventureJsonDrafts,
    scope: JsonEditScope,
    nodeId: string,
  ): ProposalWorkspace | null {
    if (scope === "document") {
      return draftsState.document
        ? { scope: "document", editor_text: draftsState.document.text }
        : null;
    }
    if (!nodeId) return null;
    const nodeDraft = draftsState.nodes.find((d) => d.id === nodeId);
    return nodeDraft ? { scope: "node", editor_text: nodeDraft.text } : null;
  }

  const activeWorkspace = resolveWorkspace(jsonDrafts, jsonScope, observedNodeId);

  function updateJsonDrafts(next: AdventureJsonDrafts) {
    const nextWorkspace = resolveWorkspace(next, jsonScope, observedNodeId);
    useAdventureAssistantStore.getState().observeEditorText(nextWorkspace?.editor_text ?? null);
    changeJsonDrafts(next);
  }

  useLayoutEffect(() => {
    useAdventureAssistantStore.getState().observeContext({
      threadKey: observedThreadKey,
      document,
      nodeId: observedNodeId,
      scope: jsonScope,
      sourceKey: observedSourceKey,
      tabKey: activeTab,
      panelKey: observedPanelKey,
    });
  }, [
    observedThreadKey,
    document,
    observedNodeId,
    jsonScope,
    observedSourceKey,
    activeTab,
    observedPanelKey,
  ]);

  useLayoutEffect(() => {
    useAdventureAssistantStore.getState().observeEditorText(activeWorkspace?.editor_text ?? null);
  }, [activeWorkspace?.editor_text]);

  useEffect(() => {
    function bumpAssistantToken() {
      useAdventureAssistantStore.getState().bumpContextToken();
    }
    function onVisibilityChange() {
      if (window.document.visibilityState === "hidden" || window.document.hidden === true) {
        bumpAssistantToken();
      }
    }
    function onPageShow(event: PageTransitionEvent) {
      if (event.persisted) bumpAssistantToken();
    }
    window.document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, []);

  function openAssistantPanel() {
    setAssistantOpen(true);
    setAssistantOpenSignal((n) => n + 1);
  }

  function closeAssistantPanel() {
    setAssistantOpen(false);
    assistantButtonRef.current?.focus({ preventScroll: true });
  }

  function handleAskAssistantFromJson(prompt: string) {
    const requestId = nextAssistantRequestIdRef.current;
    nextAssistantRequestIdRef.current += 1;
    setAssistantOpen(true);
    setAssistantOpenSignal((n) => n + 1);
    setAssistantRequest({ id: requestId, text: prompt });
  }

  function handleApplyAssistantDocument(
    rawCandidate: Record<string, unknown>,
    meta: ApplyAssistantDocumentMeta,
  ): ApplyAssistantDocumentResult {
    const storeState = useAdventureAssistantStore.getState();
    const bucketState = storeState.threads[observedThreadKey];
    const currentSnapshot: AssistantContextSnapshot = {
      document,
      source: observedSource,
      nodeId: observedNodeId,
      workspaceScope: activeWorkspace?.scope ?? null,
      editorText: activeWorkspace?.editor_text ?? null,
      threadKey: observedThreadKey,
      requestSeq: bucketState?.seq ?? 0,
      contextToken: storeState.contextToken,
    };
    const staleCheckProposal = {
      scope: meta.proposalScope,
      preview: [],
      candidateDocument: rawCandidate,
      remainingIssues: [],
      snapshotToken: meta.snapshotToken,
      status: "pending" as const,
      snapshot: meta.snapshot,
    };
    if (isProposalStale(staleCheckProposal, currentSnapshot)) {
      return { ok: false, message: STALE_PROPOSAL_MESSAGE };
    }

    let candidate: AdventureDocumentV2 | null = null;
    let structuralError: string | null = null;
    try {
      const cloned = JSON.parse(JSON.stringify(rawCandidate)) as unknown;
      if (!cloned || typeof cloned !== "object" || Array.isArray(cloned)) {
        structuralError = "Сервер вернул некорректный объект документа.";
      } else if ((cloned as Record<string, unknown>).schema_version !== document.schema_version) {
        structuralError = `Поле schema_version менять нельзя: ожидается ${document.schema_version}.`;
      } else {
        const structuralIssues = validateAdventureStructure(cloned);
        if (structuralIssues.length > 0) {
          structuralError =
            structuralIssues[0]?.message ?? "Предложенный документ не прошёл проверку структуры.";
        } else {
          candidate = cloned as AdventureDocumentV2;
        }
      }
    } catch {
      structuralError = "Не удалось обработать предложенный документ.";
    }

    if (!candidate) {
      return {
        ok: false,
        message: structuralError ?? "Предложенный документ не прошёл проверку.",
      };
    }

    if (meta.snapshot.workspaceScope === "node" && meta.snapshot.nodeId) {
      const targetId = meta.snapshot.nodeId;
      if (jsonDrafts.nodes.some((d) => d.id === targetId)) {
        updateJsonDrafts({
          ...jsonDrafts,
          nodes: jsonDrafts.nodes.filter((d) => d.id !== targetId),
        });
      }
      if (Object.prototype.hasOwnProperty.call(graphEditAnswersByNode, targetId)) {
        const nextAnswers = { ...graphEditAnswersByNode };
        delete nextAnswers[targetId];
        changeGraphEditAnswersByNode(nextAnswers);
      }
    } else if (meta.snapshot.workspaceScope === "document" && jsonDrafts.document) {
      updateJsonDrafts({ nodes: jsonDrafts.nodes });
    }

    commitChange(candidate);
    return { ok: true };
  }

  function nodeBranchLabel(node: StoryNodeV2): string {
    if (node.shared || !node.branch_id) return "Общий узел";
    return branchTitles.get(node.branch_id) ?? node.branch_id;
  }

  function issuesForNode(nodeId: string): SchemaIssue[] {
    const info = allNodes.get(nodeId);
    const turnIdx = info ? adventure.turns.findIndex((t) => t.number === info.turnNumber) : -1;
    const nodeIdx = turnIdx >= 0 && info ? info.rowIndex : -1;
    const prefix = turnIdx >= 0 && nodeIdx >= 0 ? `adventure.turns[${turnIdx}].nodes[${nodeIdx}]` : "";
    return issues.filter(
      (i) => (prefix && i.path.startsWith(prefix)) || i.message.includes(`«${nodeId}»`),
    );
  }

  function updateNode(nodeId: string, updater: (node: StoryNodeV2) => StoryNodeV2) {
    setDeleteWarning(null);
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        turns: adventure.turns.map((turn) => ({
          ...turn,
          nodes: turn.nodes.map((node) => (node.id === nodeId ? updater(node) : node)),
        })),
      },
    });
  }

  function updateTransition(trId: string, updater: (tr: TransitionV2) => TransitionV2) {
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        transitions: adventure.transitions.map((t) => (t.id === trId ? updater(t) : t)),
      },
    });
  }

  function selectNode(nodeId: string, preferredTab?: SceneTab) {
    setSelectedNodeId(nodeId);
    setSelectedTransitionId("");
    setDeleteWarning(null);
    if (preferredTab) setSceneTab(preferredTab);
  }

  function handleAddTurn() {
    const nextNumber = adventure.turns.length;
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        turns: [...adventure.turns, { number: nextNumber, nodes: [] }],
      },
    });
    setNewNodeTurn(nextNumber);
  }

  function handleRemoveLastEmptyTurn() {
    const lastTurn = adventure.turns.at(-1);
    if (!lastTurn || lastTurn.number === 0 || lastTurn.nodes.length > 0) return;
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        turns: adventure.turns.slice(0, -1),
      },
    });
    if (newNodeTurn >= lastTurn.number) {
      setNewNodeTurn(Math.max(1, lastTurn.number - 1));
    }
  }

  function handleAddBranch(e: React.FormEvent) {
    e.preventDefault();
    const title = newBranchTitle.trim();
    if (!title) return;
    const id = slugifyId("branch", new Set(adventure.branches.map((b) => b.id)));
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        branches: [...adventure.branches, { id, title }],
      },
    });
    setNewBranchTitle("");
  }

  function handleRenameBranch(branchId: string, title: string) {
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        branches: adventure.branches.map((b) => (b.id === branchId ? { ...b, title } : b)),
      },
    });
  }

  function handleDeleteBranch(branchId: string) {
    const inUse = adventure.turns.some((t) =>
      t.nodes.some((n) => !n.shared && n.branch_id === branchId),
    );
    if (inUse) {
      setDeleteWarning(`Ветка «${branchTitles.get(branchId) ?? branchId}» используется в узлах.`);
      return;
    }
    if (adventure.branches.length <= 1) {
      setDeleteWarning("В сценарии должна оставаться хотя бы одна ветка.");
      return;
    }
    setDeleteWarning(null);
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        branches: adventure.branches.filter((b) => b.id !== branchId),
      },
    });
  }

  function handleAddNode(e: React.FormEvent) {
    e.preventDefault();
    if (newNodeTurn <= 0) return;
    const existingIds = new Set(allNodes.keys());
    const id = slugifyId(newNodeKind === "ending" ? "ending" : "scene", existingIds);
    const title = newNodeTitle.trim() || (newNodeKind === "ending" ? "Новый финал" : "Новая сцена");
    const branchProps =
      newNodeBranch === "__shared__"
        ? { shared: true, branch_id: null }
        : { shared: false, branch_id: newNodeBranch };
    const defaultLoc = world.locations[0]?.id ?? "loc_1";
    const created: StoryNodeV2 =
      newNodeKind === "ending"
        ? {
            id,
            kind: "ending",
            title,
            description: "Описание финала.",
            ...branchProps,
          }
        : {
            id,
            kind: "scene",
            title,
            description: "Описание сцены.",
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

    commitChange({
      ...document,
      adventure: {
        ...adventure,
        turns: adventure.turns.map((turn) =>
          turn.number === newNodeTurn ? { ...turn, nodes: [...turn.nodes, created] } : turn,
        ),
      },
    });
    setNewNodeTitle("");
    selectNode(id, "basic");
  }

  function handleDeleteNode(nodeId: string) {
    const node = allNodes.get(nodeId)?.node;
    if (!node || node.kind === "opening") {
      setDeleteWarning("Стартовую завязку на ходу 0 удалить нельзя.");
      return;
    }
    const incoming = adventure.transitions.filter((t) => t.to_node_id === nodeId);
    if (incoming.length > 0) {
      setDeleteWarning(
        `Нельзя удалить узел «${node.title}»: сначала переназначьте или удалите ${incoming.length} входящих стрелок (${incoming.map((t) => t.id).join(", ")}).`,
      );
      return;
    }
    setDeleteWarning(null);
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        turns: adventure.turns.map((turn) => ({
          ...turn,
          nodes: turn.nodes.filter((n) => n.id !== nodeId),
        })),
        transitions: adventure.transitions.filter((t) => t.from_node_id !== nodeId),
      },
    });
    if (selectedNodeId === nodeId) {
      setSelectedNodeId(defaultNodeId);
    }
  }

  function handleMoveNodeTurn(nodeId: string, targetTurn: number) {
    const info = allNodes.get(nodeId);
    if (!info || info.node.kind === "opening" || targetTurn <= 0 || targetTurn === info.turnNumber) {
      return;
    }
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        turns: adventure.turns.map((turn) => {
          if (turn.number === info.turnNumber) {
            return { ...turn, nodes: turn.nodes.filter((n) => n.id !== nodeId) };
          }
          if (turn.number === targetTurn) {
            return { ...turn, nodes: [...turn.nodes, info.node] };
          }
          return turn;
        }),
      },
    });
  }

  function handleAddTransition(e: React.FormEvent) {
    e.preventDefault();
    const srcNode = allNodes.get(newTrFrom)?.node;
    if (!srcNode || !newTrTo) return;
    const id = slugifyId("tr", new Set(adventure.transitions.map((t) => t.id)));
    const trigger: TransitionTriggerV2 =
      srcNode.kind === "opening" || newTrApproach === "ready"
        ? { kind: "ready" }
        : { kind: "approach", approach_id: newTrApproach, outcome: newTrOutcome };
    commitChange({
      ...document,
      adventure: {
        ...adventure,
        transitions: [...adventure.transitions, { id, from_node_id: newTrFrom, to_node_id: newTrTo, trigger }],
      },
    });
    setSelectedTransitionId(id);
  }

  function quickWireCreateNode(
    fromNodeId: string,
    trigger: TransitionTriggerV2,
    kind: "scene" | "ending",
  ) {
    const srcInfo = allNodes.get(fromNodeId);
    if (!srcInfo) return;
    const targetTurn = srcInfo.turnNumber + 1;
    const result = createNodeAndWireTransition(document, {
      fromNodeId,
      trigger,
      targetTurn,
      kind,
      branchId: srcInfo.node.branch_id,
      shared: srcInfo.node.shared,
    });
    commitChange(result.document);
  }

  function handleIssueClick(issue: SchemaIssue) {
    const missing = parseMissingTransitionIssue(issue, document);
    const nodeId = missing?.nodeId ?? resolveIssueNodeId(issue, document);
    if (!nodeId) return;
    const lower = issue.message.toLowerCase();
    const needsApproachesTab =
      lower.includes("переход") ||
      lower.includes("подход") ||
      lower.includes("fallback") ||
      lower.includes("$unmatched") ||
      lower.includes("повтор");
    selectNode(nodeId, needsApproachesTab ? "approaches" : "basic");
  }

  // One row per turn; branch alternatives share the row without wrapping.
  const COLUMN_STEP = 264;
  const TURN_STEP = 248;
  const GRAPH_INSET = 14;
  const TURN_HEADER = 40;
  const CARD_W = 236;
  const CARD_H = 152;

  const displayTurns = useMemo(
    () =>
      adventure.turns.map((turn) => ({
        ...turn,
        displayNodes: sortNodesForDisplay(turn.nodes, adventure.branches),
      })),
    [adventure.turns, adventure.branches],
  );

  const displayCoords = useMemo(() => {
    const map = new Map<string, { x: number; y: number }>();
    displayTurns.forEach((turn, rowIndex) => {
      turn.displayNodes.forEach((node, columnIndex) => {
        map.set(node.id, {
          x: GRAPH_INSET + columnIndex * COLUMN_STEP,
          y: TURN_HEADER + rowIndex * TURN_STEP,
        });
      });
    });
    return map;
  }, [displayTurns]);

  const edgeRoutes = useMemo(
    () => computeEdgeRoutes(adventure.transitions, displayCoords, allNodes, CARD_W, CARD_H),
    [adventure.transitions, displayCoords, allNodes],
  );

  const maxColumns = Math.max(1, ...displayTurns.map((t) => t.displayNodes.length));
  const svgWidth = 2 * GRAPH_INSET + CARD_W + (maxColumns - 1) * COLUMN_STEP;
  const svgHeight = TURN_HEADER + Math.max(0, displayTurns.length - 1) * TURN_STEP + CARD_H + GRAPH_INSET;
  const cardTurns = cardsExpanded ? displayTurns : displayTurns.slice(0, 1);
  const previewHeight = TURN_HEADER + CARD_H + GRAPH_INSET;
  const previewWidth = 2 * GRAPH_INSET + CARD_W
    + Math.max(0, (displayTurns[0]?.displayNodes.length ?? 0) - 1) * COLUMN_STEP;

  const focusNodeId = activeTransition ? activeTransition.from_node_id : activeNode?.id ?? "";
  const connectedNodeIds = useMemo(() => {
    const set = new Set<string>();
    if (activeTransition) {
      set.add(activeTransition.from_node_id);
      set.add(activeTransition.to_node_id);
      return set;
    }
    if (!focusNodeId) return set;
    set.add(focusNodeId);
    for (const tr of adventure.transitions) {
      if (tr.from_node_id === focusNodeId) set.add(tr.to_node_id);
      if (tr.to_node_id === focusNodeId) set.add(tr.from_node_id);
    }
    return set;
  }, [activeTransition, focusNodeId, adventure.transitions]);

  const fromNodeInfo = allNodes.get(newTrFrom);
  const fromNodeObj = fromNodeInfo?.node;
  const fromTurnNum = fromNodeInfo?.turnNumber ?? 0;
  const nextTurnTargets = useMemo(
    () =>
      [...allNodes.values()].filter((x) => x.turnNumber === fromTurnNum + 1),
    [allNodes, fromTurnNum],
  );
  const otherTurnTargets = useMemo(
    () =>
      [...allNodes.values()].filter((x) => x.turnNumber > 0 && x.turnNumber !== fromTurnNum + 1),
    [allNodes, fromTurnNum],
  );

  const fromApproachOptions =
    fromNodeObj?.kind === "opening"
      ? ["ready"]
      : fromNodeObj?.kind === "scene"
        ? [
            ...fromNodeObj.approaches.map((a) => a.id),
            ...(fromNodeObj.fallback ? ["$improvised"] : []),
            "$unmatched",
          ]
        : [];

  const formGrid = preview
    ? "grid grid-cols-1 gap-2 text-xs @sm:grid-cols-2"
    : "grid grid-cols-2 gap-2 text-xs";
  const lastTurn = adventure.turns.at(-1);
  const canDeleteLastTurn = Boolean(lastTurn && lastTurn.number > 0 && lastTurn.nodes.length === 0);

  return (
    <section
      className={
        preview
          ? "@container grid min-w-0 grid-cols-1 gap-4 wrap-anywhere [&_input]:max-w-full [&_input]:min-w-0 [&_label]:min-w-0 [&_select]:min-w-0 [&_textarea]:min-w-0"
          : "grid min-w-0 gap-5"
      }
      aria-labelledby="adventure-editor-heading"
    >
      {/* Header with inline metadata editor + Undo/Redo */}
      <header className={preview ? "card p-4 sm:p-5" : "rounded-2xl border border-line bg-surface p-5"}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <p className="text-xs text-muted">
              {world.title} · Редактор графа v2 · Веток: {adventure.branches.length} · Ходов: {adventure.turns.length} · Узлов: {allNodes.size} · Стрелок: {adventure.transitions.length}
            </p>
            <h2 id="adventure-editor-heading" className="mt-0.5 font-heading text-2xl font-semibold text-ink">
              {adventure.title}
            </h2>
            <p className="mt-1 text-sm text-ink-2">{adventure.premise}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleUndo}
              disabled={historyRef.current.past.length === 0}
              className="btn px-3 py-1.5 text-xs"
              title="Отменить последнее изменение (Ctrl+Z)"
            >
              Отменить
            </button>
            <button
              type="button"
              onClick={handleRedo}
              disabled={historyRef.current.future.length === 0}
              className="btn px-3 py-1.5 text-xs"
              title="Повторить отменённое изменение (Ctrl+Shift+Z)"
            >
              Повторить
            </button>
            <button
              type="button"
              onClick={() => setEditingMeta((v) => !v)}
              className={`btn px-3 py-1.5 text-xs ${editingMeta ? "border-accent bg-accent/15" : ""}`}
            >
              {editingMeta ? "Скрыть описание" : "Название и завязка"}
            </button>
          </div>
        </div>

        {editingMeta && (
          <div className="mt-3 grid gap-3 border-t border-line pt-3 sm:grid-cols-2">
            <label className="grid gap-1 text-xs text-muted">
              Название приключения
              <input
                type="text"
                value={adventure.title}
                onChange={(e) =>
                  commitChange({
                    ...document,
                    adventure: { ...adventure, title: e.target.value },
                  })
                }
                className="field px-2.5 py-1.5 text-sm"
              />
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Завязка (premise)
              <input
                type="text"
                value={adventure.premise}
                onChange={(e) =>
                  commitChange({
                    ...document,
                    adventure: { ...adventure, premise: e.target.value },
                  })
                }
                className="field px-2.5 py-1.5 text-sm"
              />
            </label>
          </div>
        )}
      </header>

      {/* Interactive validation issues banner */}
      {issues.length > 0 && (
        <div role="alert" className="rounded-2xl border border-bad/40 bg-ember-bg p-4 text-sm text-bad">
          <p className="font-semibold">Ошибки графа ({issues.length}) — исправьте перед сохранением:</p>
          <ul className="mt-2 space-y-1.5 break-words">
            {issues.map((issue, idx) => {
              const missingHint = parseMissingTransitionIssue(issue, document);
              const targetNodeId = missingHint?.nodeId ?? resolveIssueNodeId(issue, document);
              return (
                <li key={idx} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface/40 px-2.5 py-1.5">
                  <button
                    type="button"
                    onClick={() => handleIssueClick(issue)}
                    className="min-w-0 flex-1 text-left hover:underline"
                    title={targetNodeId ? "Нажмите, чтобы перейти к проблемному узлу" : undefined}
                  >
                    <code className="text-xs opacity-80">{issue.path}</code> — {issue.message}
                  </button>
                  {missingHint && (
                    <div className="flex shrink-0 gap-1.5">
                      <button
                        type="button"
                        onClick={() =>
                          quickWireCreateNode(missingHint.nodeId, missingHint.trigger, "scene")
                        }
                        className="btn px-2 py-1 text-xs text-ink"
                      >
                        + Сцена и связать
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          quickWireCreateNode(missingHint.nodeId, missingHint.trigger, "ending")
                        }
                        className="btn px-2 py-1 text-xs text-ink"
                      >
                        + Финал и связать
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {deleteWarning && (
        <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-accent/50 bg-accent/10 px-4 py-2.5 text-sm text-ink">
          <span>{deleteWarning}</span>
          <button
            type="button"
            onClick={() => setDeleteWarning(null)}
            className="btn px-2 py-0.5 text-xs"
          >
            Закрыть
          </button>
        </div>
      )}

      {missingNodeDrafts.length > 0 && (
        <details className="rounded-xl border border-line bg-surface p-4 text-sm">
          <summary className="cursor-pointer">Черновики JSON отсутствующих узлов ({missingNodeDrafts.length})</summary>
          <p className="my-2 text-muted">Этих узлов больше нет в графе. Скопируйте нужный текст перед сбросом.</p>
          {missingNodeDrafts.map(({ id, text }) => (
            <div key={id} className="grid gap-2 py-2">
              <textarea aria-label={`Черновик JSON: ${id}`} className="field p-2 font-mono text-xs" rows={5} value={text} readOnly />
              <button
                type="button"
                className="btn justify-self-start px-2 py-1 text-xs"
                onClick={() => updateJsonDrafts({ ...jsonDrafts, nodes: jsonDrafts.nodes.filter((draft) => draft.id !== id) })}
              >
                Сбросить черновик {id}
              </button>
            </div>
          ))}
        </details>
      )}

      {/* Compact Structural Toolbar */}
      <section
        className={preview ? "card grid min-w-0 grid-cols-1 gap-3 p-3.5" : "grid gap-3 rounded-2xl border border-line bg-surface p-4"}
        aria-label="Конструктор графа"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={handleAddTurn} className="btn px-3 py-1.5 text-xs">
              + Добавить ход
            </button>
            <button
              type="button"
              onClick={() => setActiveTool((t) => (t === "add_node" ? "none" : "add_node"))}
              className={`btn px-3 py-1.5 text-xs ${activeTool === "add_node" ? "border-accent bg-accent/15" : ""}`}
            >
              + Добавить узел
            </button>
            <button
              type="button"
              onClick={() => setActiveTool((t) => (t === "add_edge" ? "none" : "add_edge"))}
              className={`btn px-3 py-1.5 text-xs ${activeTool === "add_edge" ? "border-accent bg-accent/15" : ""}`}
            >
              + Добавить переход
            </button>
            <button
              type="button"
              onClick={() => setActiveTool((t) => (t === "branches" ? "none" : "branches"))}
              className={`btn px-3 py-1.5 text-xs ${activeTool === "branches" ? "border-accent bg-accent/15" : ""}`}
            >
              Ходы и ветки ({adventure.branches.length})
            </button>
            <button
              type="button"
              onClick={() => setActiveTool((t) => (t === "world" ? "none" : "world"))}
              className={`btn px-3 py-1.5 text-xs ${activeTool === "world" ? "border-accent bg-accent/15" : ""}`}
            >
              Справочник мира
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            {adventure.branches.map((b) => (
              <span key={b.id} className="rounded-lg border border-line bg-raised px-2 py-0.5 text-ink-2">
                {b.title}
              </span>
            ))}
          </div>
        </div>

        {activeTool === "branches" && (
          <div className="grid gap-3 rounded-xl border border-line bg-raised p-3 text-xs md:grid-cols-2">
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-ink">Ветки сюжета</span>
                {canDeleteLastTurn && (
                  <button
                    type="button"
                    onClick={handleRemoveLastEmptyTurn}
                    className="btn px-2 py-1 text-xs text-bad"
                  >
                    Удалить пустой ход {lastTurn?.number}
                  </button>
                )}
              </div>
              <div className="space-y-1.5">
                {adventure.branches.map((b) => (
                  <div key={b.id} className="flex items-center gap-2">
                    <input
                      type="text"
                      aria-label={`Название ветки ${b.id}`}
                      value={b.title}
                      onChange={(e) => handleRenameBranch(b.id, e.target.value)}
                      className="field flex-1 px-2 py-1 text-xs"
                    />
                    <span className="shrink-0 text-muted">{b.id}</span>
                    <button
                      type="button"
                      onClick={() => handleDeleteBranch(b.id)}
                      className="btn px-2 py-1 text-xs text-bad"
                    >
                      Удалить
                    </button>
                  </div>
                ))}
              </div>
            </div>
            <form onSubmit={handleAddBranch} className="space-y-2">
              <span className="block font-semibold text-ink">Новая ветка</span>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={newBranchTitle}
                  onChange={(e) => setNewBranchTitle(e.target.value)}
                  placeholder="Название ветки"
                  className="field flex-1 px-2.5 py-1.5 text-xs"
                />
                <button type="submit" className="btn btn-primary px-3 py-1.5 text-xs">
                  Добавить ветку
                </button>
              </div>
              <p className="text-muted">
                Совет: порядок веток сверху задаёт дорожки (swimlanes) в визуальном графе.
              </p>
            </form>
          </div>
        )}

        {activeTool === "add_node" && (
          <form onSubmit={handleAddNode} className="grid gap-2 rounded-xl border border-line bg-raised p-3 sm:grid-cols-2 lg:grid-cols-5">
            <label className="grid gap-1 text-xs text-muted">
              Ход
              <select
                value={newNodeTurn}
                onChange={(e) => setNewNodeTurn(Number(e.target.value))}
                className="field px-2 py-1.5 text-xs"
              >
                {adventure.turns
                  .filter((t) => t.number > 0)
                  .map((t) => (
                    <option key={t.number} value={t.number}>
                      Ход {t.number}
                    </option>
                  ))}
              </select>
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Тип
              <select
                value={newNodeKind}
                onChange={(e) => setNewNodeKind(e.target.value as "scene" | "ending")}
                className="field px-2 py-1.5 text-xs"
              >
                <option value="scene">Сцена</option>
                <option value="ending">Финал</option>
              </select>
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Ветка
              <select
                value={newNodeBranch}
                onChange={(e) => setNewNodeBranch(e.target.value)}
                className="field px-2 py-1.5 text-xs"
              >
                <option value="__shared__">Общий узел</option>
                {adventure.branches.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.title}
                  </option>
                ))}
              </select>
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Заголовок узла
              <input
                type="text"
                value={newNodeTitle}
                onChange={(e) => setNewNodeTitle(e.target.value)}
                placeholder="Заголовок узла"
                className="field px-2 py-1.5 text-xs"
              />
            </label>
            <div className="flex items-end">
              <button type="submit" className="btn btn-primary w-full px-3 py-1.5 text-xs">
                Создать узел
              </button>
            </div>
          </form>
        )}

        {activeTool === "add_edge" && (
          <form onSubmit={handleAddTransition} className="grid gap-2 rounded-xl border border-line bg-raised p-3 sm:grid-cols-2 lg:grid-cols-5">
            <label className="grid gap-1 text-xs text-muted">
              Откуда
              <select
                value={newTrFrom}
                onChange={(e) => {
                  const id = e.target.value;
                  setNewTrFrom(id);
                  const srcInfo = allNodes.get(id);
                  const n = srcInfo?.node;
                  if (n?.kind === "opening") setNewTrApproach("ready");
                  else if (n?.kind === "scene") setNewTrApproach(n.approaches[0]?.id ?? "$unmatched");
                  if (srcInfo) {
                    const nextTarget = [...allNodes.values()].find(
                      (x) => x.turnNumber === srcInfo.turnNumber + 1,
                    );
                    if (nextTarget) setNewTrTo(nextTarget.node.id);
                  }
                }}
                className="field px-2 py-1.5 text-xs"
              >
                {[...allNodes.values()]
                  .filter((x) => x.node.kind !== "ending")
                  .map(({ node, turnNumber }) => (
                    <option key={node.id} value={node.id}>
                      Ход {turnNumber}: {node.title}
                    </option>
                  ))}
              </select>
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Куда
              <select
                value={newTrTo}
                onChange={(e) => setNewTrTo(e.target.value)}
                className="field px-2 py-1.5 text-xs"
              >
                {nextTurnTargets.length > 0 && (
                  <optgroup label={`Ход ${fromTurnNum + 1} (подходит)`}>
                    {nextTurnTargets.map(({ node }) => (
                      <option key={node.id} value={node.id}>
                        {node.title} ({nodeBranchLabel(node)})
                      </option>
                    ))}
                  </optgroup>
                )}
                {otherTurnTargets.length > 0 && (
                  <optgroup label="Другие ходы">
                    {otherTurnTargets.map(({ node, turnNumber }) => (
                      <option key={node.id} value={node.id}>
                        Ход {turnNumber}: {node.title}
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Триггер
              <select
                value={newTrApproach}
                onChange={(e) => setNewTrApproach(e.target.value)}
                className="field px-2 py-1.5 text-xs"
              >
                {fromApproachOptions.map((ap) => (
                  <option key={ap} value={ap}>
                    {ap}
                  </option>
                ))}
              </select>
            </label>
            <label className="grid gap-1 text-xs text-muted">
              Исход
              <select
                value={newTrOutcome}
                onChange={(e) => setNewTrOutcome(e.target.value as "success" | "failure")}
                disabled={fromNodeObj?.kind === "opening" || newTrApproach === "ready"}
                className="field px-2 py-1.5 text-xs"
              >
                <option value="success">Успех</option>
                <option value="failure">Провал</option>
              </select>
            </label>
            <div className="flex items-end">
              <button type="submit" className="btn btn-primary w-full px-3 py-1.5 text-xs">
                Создать переход
              </button>
            </div>
          </form>
        )}

        {activeTool === "world" && <WorldQuickPanel document={document} onChange={commitChange} />}
      </section>

      {/* Turn graph with a compact card preview */}
      <div className={preview ? "card min-w-0 overflow-hidden p-4" : "min-w-0 overflow-hidden rounded-2xl border border-line bg-surface p-4"}>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-3">
                <h3 className="font-heading text-lg text-ink">Граф по ходам</h3>
                <div className="flex items-center gap-0.5 rounded-lg border border-line bg-raised p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => setGraphView("cards")}
                    className={`rounded-md px-2 py-1 transition ${
                      graphView === "cards" ? "bg-accent/20 text-ink" : "text-ink-2 hover:text-ink"
                    }`}
                  >
                    Карточки
                  </button>
                  <button
                    type="button"
                    onClick={() => setGraphView("diagram")}
                    className={`rounded-md px-2 py-1 transition ${
                      graphView === "diagram" ? "bg-accent/20 text-ink" : "text-ink-2 hover:text-ink"
                    }`}
                  >
                    Схема
                  </button>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
                  <span className="inline-flex items-center gap-1">
                    <span className="h-0.5 w-4 bg-[#2f855a]" /> успех
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-0.5 w-4 bg-[#c25e3b]" /> провал
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-0.5 w-4 border-t-2 border-dashed border-accent" /> переход в другую ветку
                  </span>
                </div>
              </div>
              {graphView === "cards" && (
                <button
                  ref={expandCardsRef}
                  type="button"
                  className="btn px-3 py-1.5 text-xs"
                  aria-haspopup="dialog"
                  onClick={() => setCardsExpanded(true)}
                >
                  На весь экран
                </button>
              )}
              {(() => {
                const previewTrId = hoveredTransitionId || selectedTransitionId;
                const previewTr = previewTrId
                  ? adventure.transitions.find((t) => t.id === previewTrId)
                  : undefined;
                if (!previewTr) return null;
                const src = allNodes.get(previewTr.from_node_id)?.node;
                const dst = allNodes.get(previewTr.to_node_id)?.node;
                return (
                  <span className="rounded-lg border border-accent/40 bg-accent/10 px-2.5 py-1 text-xs text-ink">
                    {src?.title ?? previewTr.from_node_id}: {triggerLabel(previewTr.trigger, src)} →{" "}
                    <strong>{dst?.title ?? previewTr.to_node_id}</strong>
                  </span>
                );
              })()}
            </div>

            {graphView === "diagram" ? (
              <AdventureGraphDiagram
                document={document}
                selectedNodeId={selectedNodeId}
                onSelectNode={(nodeId) => selectNode(nodeId)}
              />
            ) : (() => {
            const canvas = (
              <div className="relative" style={{ width: cardsExpanded ? svgWidth : previewWidth, height: cardsExpanded ? svgHeight : previewHeight }}>
                {cardTurns.map((turn, rowIndex) => (
                  <div
                    key={turn.number}
                    className="pointer-events-none absolute z-10 rounded-lg bg-raised px-3 py-1 text-xs font-semibold text-muted"
                    style={{ left: GRAPH_INSET, top: 6 + rowIndex * TURN_STEP }}
                  >
                    Ход {turn.number} ({turn.nodes.length})
                  </div>
                ))}

                {/* SVG Edges Layer */}
                {cardsExpanded && <svg
                  width={svgWidth}
                  height={svgHeight}
                  className="pointer-events-none absolute inset-0"
                  aria-label="Стрелки переходов сюжета"
                >
                  <defs>
                    <marker id="arrow-default" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                      <path d="M0,1 L7,4 L0,7 Z" fill="currentColor" className="text-muted" />
                    </marker>
                    <marker id="arrow-success" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                      <path d="M0,1 L7,4 L0,7 Z" fill="#2f855a" />
                    </marker>
                    <marker id="arrow-failure" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                      <path d="M0,1 L7,4 L0,7 Z" fill="#c25e3b" />
                    </marker>
                    <marker id="arrow-ready" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                      <path d="M0,1 L7,4 L0,7 Z" fill="#2d8a7e" />
                    </marker>
                    <marker id="arrow-active" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                      <path d="M0,1 L7,4 L0,7 Z" fill="currentColor" className="text-accent" />
                    </marker>
                  </defs>

                  {edgeRoutes.map((route) => {
                    const tr = route.transition;
                    const srcNode = allNodes.get(tr.from_node_id)?.node;
                    const isSelected = selectedTransitionId === tr.id;
                    const isHovered = hoveredTransitionId === tr.id;
                    const touchesFocus =
                      isSelected ||
                      tr.from_node_id === focusNodeId ||
                      tr.to_node_id === focusNodeId;

                    const stroke = isSelected
                      ? "var(--tf-accent, #c98a4b)"
                      : route.isReady
                        ? "#2d8a7e"
                        : route.isFailure
                          ? "#c25e3b"
                          : "#2f855a";
                    const markerId = isSelected
                      ? "url(#arrow-active)"
                      : route.isReady
                        ? "url(#arrow-ready)"
                        : route.isFailure
                          ? "url(#arrow-failure)"
                          : "url(#arrow-success)";
                    const dstNode = allNodes.get(tr.to_node_id)?.node;

                    return (
                      <g
                        key={tr.id}
                        className="cursor-pointer transition-opacity"
                        style={{ opacity: focusNodeId && !touchesFocus && !isHovered ? 0.25 : 1 }}
                        onMouseEnter={() => setHoveredTransitionId(tr.id)}
                        onMouseLeave={() => setHoveredTransitionId((cur) => (cur === tr.id ? "" : cur))}
                        onClick={() => {
                          setSelectedTransitionId(tr.id);
                          setSelectedNodeId(tr.from_node_id);
                          setCardsExpanded(false);
                        }}
                        aria-label={`Стрелка ${tr.id}: ${triggerLabel(tr.trigger, srcNode)}`}
                      >
                        <title>
                          {`${srcNode?.title ?? tr.from_node_id}: ${triggerLabel(tr.trigger, srcNode)} → ${dstNode?.title ?? tr.to_node_id}`}
                        </title>
                        <path d={route.pathD} fill="none" stroke="transparent" strokeWidth={14} pointerEvents="stroke" />
                        <path
                          d={route.pathD}
                          fill="none"
                          stroke={stroke}
                          strokeWidth={isSelected || isHovered ? 3 : 2}
                          strokeDasharray={route.isCrossBranch ? "6 4" : undefined}
                          markerEnd={markerId}
                        />
                      </g>
                    );
                  })}
                </svg>}

                {/* Positioned Node Cards */}
                {cardTurns.map((turn) =>
                  turn.displayNodes.map((node) => {
                    const coord = displayCoords.get(node.id);
                    if (!coord) return null;
                    const isSelected = !activeTransition && activeNode?.id === node.id;
                    const isNeighbor = !focusNodeId || connectedNodeIds.has(node.id);
                    const nodeIssues = issuesForNode(node.id);
                    const missingOutputs = countMissingOutputs(node, adventure.transitions);

                    return (
                      <button
                        key={node.id}
                        type="button"
                        onClick={() => {
                          selectNode(node.id);
                          if (cardsExpanded) setCardsExpanded(false);
                        }}
                        style={{
                          left: `${coord.x}px`,
                          top: `${coord.y}px`,
                          width: `${CARD_W}px`,
                          height: `${CARD_H}px`,
                          opacity: isNeighbor ? 1 : 0.58,
                        }}
                        className={`absolute flex flex-col justify-between rounded-xl border p-3 text-left transition ${KIND_STYLES[node.kind]} ${
                          isSelected ? "ring-2 ring-accent shadow-md" : "hover:border-accent"
                        } ${nodeIssues.length > 0 ? "border-bad" : ""}`}
                      >
                        <div className="space-y-1">
                          <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
                            <span className="truncate font-semibold uppercase tracking-wide">
                              {KIND_LABELS[node.kind]} · {nodeBranchLabel(node)}
                            </span>
                            <span className="shrink-0 font-mono text-[10px]">{node.id}</span>
                          </div>
                          <p className="line-clamp-2 text-sm font-semibold text-ink">{node.title}</p>
                        </div>

                        <div className="space-y-1">
                          {node.kind === "scene" && (
                            <p className="line-clamp-1 text-xs text-muted">{node.objective}</p>
                          )}
                          <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]">
                            <span className="text-muted">
                              {node.kind === "scene"
                                ? `Подходов: ${node.approaches.length}`
                                : node.kind === "opening"
                                  ? "Старт хода 0"
                                  : "Завершение"}
                            </span>
                            {missingOutputs > 0 && (
                              <span className="rounded bg-bad/20 px-1.5 py-0.5 font-medium text-bad">
                                Нет выходов: {missingOutputs}
                              </span>
                            )}
                            {missingOutputs === 0 && nodeIssues.length > 0 && (
                              <span className="rounded bg-bad/20 px-1.5 py-0.5 font-medium text-bad">
                                Ошибок: {nodeIssues.length}
                              </span>
                            )}
                          </div>
                        </div>
                      </button>
                    );
                  }),
                )}
              </div>
            );
            return (
              <>
                <div style={{ minHeight: previewHeight }} className="overflow-x-auto">
                  {!cardsExpanded && canvas}
                </div>
                {displayTurns.length > 1 && (
                  <p className="mt-1 text-xs text-muted">Показан первый ход из {displayTurns.length}. Весь граф доступен в полноэкранном режиме.</p>
                )}
                {cardsExpanded && (
                  <dialog
                    ref={cardsDialogRef}
                    aria-label="Карточки графа по ходам"
                    className="fixed inset-0 m-0 h-dvh max-h-none w-full max-w-none overflow-hidden bg-surface p-3 text-ink open:flex open:flex-col"
                    onCancel={(event) => {
                      event.preventDefault();
                      setCardsExpanded(false);
                    }}
                  >
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <h3 className="font-heading text-lg">Граф по ходам · Карточки</h3>
                      <button type="button" className="btn px-3 py-1.5 text-xs" title="Свернуть карточки (Esc)" onClick={() => setCardsExpanded(false)}>
                        Свернуть
                      </button>
                    </div>
                    <div className="min-h-0 flex-1 overflow-auto overscroll-contain rounded-xl border border-line bg-raised/30" tabIndex={0} aria-label="Полный граф ходов">
                      {canvas}
                    </div>
                    <p className="mt-2 text-xs text-muted">Нажмите на карточку или стрелку, чтобы открыть её настройки. Esc — свернуть.</p>
                  </dialog>
                )}
              </>
            );
            })()}

            {/* Graph Arrow Callout / Notes */}
            {focusNodeId && (() => {
              const focusNode = allNodes.get(focusNodeId)?.node;
              if (!focusNode) return null;
              const outgoing = adventure.transitions.filter((t) => t.from_node_id === focusNodeId);
              const incoming = adventure.transitions.filter((t) => t.to_node_id === focusNodeId);
              return (
                <div className="mt-3 space-y-2 rounded-xl border border-line bg-raised p-3 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-ink">
                      Пометка по стрелкам · {focusNode.title}
                    </span>
                    <span className="text-[11px] text-muted">
                      Наведите на стрелку или метку, чтобы подсветить маршрут
                    </span>
                  </div>
                  {outgoing.length > 0 ? (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-muted">Исходящие:</span>
                      {outgoing.map((tr) => {
                        const dst = allNodes.get(tr.to_node_id)?.node;
                        const isReady = tr.trigger.kind === "ready";
                        const isFailure =
                          tr.trigger.kind === "approach" && tr.trigger.outcome === "failure";
                        const dotColor = isReady
                          ? "bg-[#2d8a7e]"
                          : isFailure
                            ? "bg-[#c25e3b]"
                            : "bg-[#2f855a]";
                        const cross = Boolean(
                          dst && !focusNode.shared && !dst.shared && focusNode.branch_id !== dst.branch_id,
                        );
                        const active =
                          selectedTransitionId === tr.id || hoveredTransitionId === tr.id;
                        const trigger = tr.trigger;
                        const actionName = triggerActionName(trigger, focusNode);
                        const outcomeTag =
                          trigger.kind === "ready"
                            ? "ready"
                            : trigger.outcome === "success"
                              ? "успех"
                              : "провал";

                        return (
                          <button
                            key={tr.id}
                            type="button"
                            onMouseEnter={() => setHoveredTransitionId(tr.id)}
                            onMouseLeave={() =>
                              setHoveredTransitionId((cur) => (cur === tr.id ? "" : cur))
                            }
                            onClick={() => {
                              setSelectedTransitionId(tr.id);
                              setSelectedNodeId(focusNode.id);
                            }}
                            className={`inline-flex items-center gap-1.5 rounded-lg border bg-surface px-2.5 py-1 text-left transition ${
                              cross ? "border-dashed" : ""
                            } ${
                              active
                                ? "border-accent ring-1 ring-accent text-ink"
                                : "border-line text-ink-2 hover:border-accent"
                            }`}
                          >
                            <span className={`h-2 w-2 shrink-0 rounded-full ${dotColor}`} />
                            <span className="font-medium text-ink">
                              [{outcomeTag}] {actionName}
                            </span>
                            <span className="text-muted">▸ {dst?.title ?? tr.to_node_id}</span>
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="text-muted">
                      {focusNode.kind === "ending"
                        ? "Финальный узел — исходящих стрелок нет."
                        : "У этого узла пока нет исходящих стрелок."}
                    </p>
                  )}
                  {incoming.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
                      <span>Входящие:</span>
                      {incoming.map((tr) => {
                        const src = allNodes.get(tr.from_node_id)?.node;
                        return (
                          <button
                            key={tr.id}
                            type="button"
                            onMouseEnter={() => setHoveredTransitionId(tr.id)}
                            onMouseLeave={() =>
                              setHoveredTransitionId((cur) => (cur === tr.id ? "" : cur))
                            }
                            onClick={() => {
                              setSelectedTransitionId(tr.id);
                              setSelectedNodeId(tr.from_node_id);
                            }}
                            className="rounded border border-line bg-surface px-2 py-0.5 text-ink-2 hover:border-accent"
                          >
                            ← {src?.title ?? tr.from_node_id}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })()}
          </div>

      {/* Two-Column Detail Workspace: Nodes & Arrows or AI Assistant (Left) + Inspector (Right) */}
      <div
        className={
          preview
            ? "grid min-w-0 grid-cols-1 items-start gap-4 @2xl:grid-cols-[minmax(320px,0.9fr)_minmax(0,1.25fr)]"
            : "grid min-w-0 items-start gap-5 lg:grid-cols-[minmax(340px,0.9fr)_minmax(0,1.25fr)]"
        }
      >
        {/* Left Column: AI Assistant (when open) or Accessible Graph Outline (with error filter & active selection highlight) */}
        {assistantOpen ? (
          <AdventureAssistantPanel
            document={document}
            selectedNode={activeNode ?? null}
            source={observedSource}
            historyDocId={observedHistoryDocId}
            workspace={activeWorkspace}
            request={assistantRequest}
            openSignal={assistantOpenSignal}
            parentObservesContext
            className={
              preview
                ? "@2xl:max-h-[75vh] @2xl:overflow-y-auto"
                : "lg:max-h-[75vh] lg:overflow-y-auto"
            }
            onConsumeRequest={(id) =>
              setAssistantRequest((cur) => (cur && cur.id === id ? null : cur))
            }
            onApplyDocument={handleApplyAssistantDocument}
            onSelectNode={(nodeId) => selectNode(nodeId)}
            onClose={closeAssistantPanel}
          />
        ) : (
          <div
            className={`${
              preview ? "card p-4 @2xl:max-h-[75vh] @2xl:overflow-y-auto" : "rounded-2xl border border-line bg-surface p-4 lg:max-h-[75vh] lg:overflow-y-auto"
            } min-w-0`}
          >
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-heading text-base text-ink">Узлы и стрелки</h3>
            <div className="flex gap-1.5 text-xs">
              <button
                type="button"
                onClick={() => setOutlineFilter("all")}
                className={`btn px-2.5 py-1 text-xs ${outlineFilter === "all" ? "border-accent bg-accent/15" : ""}`}
              >
                Все ({allNodes.size})
              </button>
              <button
                type="button"
                onClick={() => setOutlineFilter("errors")}
                className={`btn px-2.5 py-1 text-xs ${outlineFilter === "errors" ? "border-bad bg-bad/15 text-bad" : ""}`}
              >
                С ошибками
              </button>
            </div>
          </div>

          <div className="space-y-3">
            {adventure.turns.map((turn) => {
              const visibleNodes =
                outlineFilter === "errors"
                  ? turn.nodes.filter((n) => issuesForNode(n.id).length > 0)
                  : turn.nodes;
              if (outlineFilter === "errors" && visibleNodes.length === 0) return null;

              return (
                <div key={turn.number} className="rounded-xl border border-line bg-raised p-3">
                  <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
                    Ход {turn.number}
                  </p>
                  <ul className="space-y-2">
                    {visibleNodes.map((node) => {
                      const outgoing = adventure.transitions.filter((t) => t.from_node_id === node.id);
                      const nodeErrs = issuesForNode(node.id);
                      const isNodeSelected = !activeTransition && activeNode?.id === node.id;
                      const isTransitionSource = activeTransition?.from_node_id === node.id;
                      return (
                        <li
                          key={node.id}
                          className={`rounded-lg border p-2.5 transition ${
                            isNodeSelected
                              ? "border-accent bg-accent/5 ring-1 ring-accent"
                              : isTransitionSource
                                ? "border-accent/50 bg-surface"
                                : "border-line bg-surface"
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <button
                              type="button"
                              onClick={() => selectNode(node.id)}
                              className="text-left text-sm font-semibold text-ink hover:text-accent"
                            >
                              [{KIND_LABELS[node.kind]}] {node.title}
                            </button>
                            <span className="text-xs text-muted">{nodeBranchLabel(node)}</span>
                          </div>
                          {nodeErrs.length > 0 && (
                            <div className="mt-1 space-y-0.5">
                              {nodeErrs.map((iss, i) => (
                                <p key={i} className="text-xs text-bad">
                                  {iss.message}
                                </p>
                              ))}
                            </div>
                          )}
                          {outgoing.length > 0 && (
                            <div className="mt-2 flex flex-wrap gap-1.5">
                              {outgoing.map((tr) => {
                                const dst = allNodes.get(tr.to_node_id);
                                const cross = Boolean(
                                  dst && !node.shared && !dst.node.shared && node.branch_id !== dst.node.branch_id,
                                );
                                return (
                                  <button
                                    key={tr.id}
                                    type="button"
                                    onMouseEnter={() => setHoveredTransitionId(tr.id)}
                                    onMouseLeave={() =>
                                      setHoveredTransitionId((cur) => (cur === tr.id ? "" : cur))
                                    }
                                    onClick={() => {
                                      setSelectedTransitionId(tr.id);
                                      setSelectedNodeId(node.id);
                                    }}
                                    className={`rounded-lg border px-2 py-1 text-xs transition ${
                                      selectedTransitionId === tr.id
                                        ? "border-accent bg-accent/15 ring-1 ring-accent text-ink"
                                        : hoveredTransitionId === tr.id
                                          ? "border-accent bg-raised text-ink"
                                          : "border-line bg-raised text-ink-2 hover:border-accent"
                                    }`}
                                  >
                                    {triggerLabel(tr.trigger, node)} → {dst?.node.title ?? tr.to_node_id}
                                    {cross ? " (другая ветка)" : ""}
                                  </button>
                                );
                              })}
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              );
            })}
          </div>
          </div>
        )}

        {/* Right Column: Sticky Inspector Panel */}
        <section
          className={`${
            preview ? "card p-4 @2xl:sticky @2xl:top-4" : "rounded-2xl border border-line bg-surface p-5 lg:sticky lg:top-4"
          } min-w-0 self-start`}
          aria-label="Параметры выбранного элемента"
        >
          {playtest?.panel}
          {activeTransition ? (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
                <div>
                  <span className="text-xs font-medium uppercase tracking-wide text-muted">
                    Переход · {activeTransition.id}
                  </span>
                  <h3 className="font-heading text-lg text-ink">Параметры стрелки</h3>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => setSelectedTransitionId("")}
                    className="btn px-2.5 py-1 text-xs"
                  >
                    ← К узлу
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const fromId = activeTransition.from_node_id;
                      commitChange({
                        ...document,
                        adventure: {
                          ...adventure,
                          transitions: adventure.transitions.filter((t) => t.id !== activeTransition.id),
                        },
                      });
                      setSelectedTransitionId("");
                      setSelectedNodeId(fromId);
                    }}
                    className="btn px-2.5 py-1 text-xs text-bad"
                  >
                    Удалить стрелку
                  </button>
                </div>
              </div>

              {(() => {
                const srcInfo = allNodes.get(activeTransition.from_node_id);
                const srcNode = srcInfo?.node;
                const srcTurn = srcInfo?.turnNumber ?? 0;
                const targetCandidates = [...allNodes.values()].filter(
                  (x) => x.turnNumber > 0 && x.node.id !== activeTransition.from_node_id,
                );
                const recommendedTargets = targetCandidates.filter((x) => x.turnNumber === srcTurn + 1);
                const otherTargets = targetCandidates.filter((x) => x.turnNumber !== srcTurn + 1);
                const srcTriggers =
                  srcNode?.kind === "scene"
                    ? [
                        ...srcNode.approaches.map((a) => ({ id: a.id, label: `${a.title} (${a.id})` })),
                        ...(srcNode.fallback ? [{ id: "$improvised", label: "Импровизация ($improvised)" }] : []),
                        { id: "$unmatched", label: "Неподходящая заявка ($unmatched)" },
                      ]
                    : [];

                return (
                  <div className="space-y-3 text-sm">
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-raised px-3 py-2 text-xs">
                      <span>
                        От узла: <strong>{srcNode?.title ?? activeTransition.from_node_id}</strong> (ход {srcTurn})
                      </span>
                      <div className="flex gap-2">
                        <button
                          type="button"
                          onClick={() => selectNode(activeTransition.from_node_id)}
                          className="text-accent hover:underline"
                        >
                          Открыть источник
                        </button>
                        <button
                          type="button"
                          onClick={() => selectNode(activeTransition.to_node_id)}
                          className="text-accent hover:underline"
                        >
                          Открыть цель →
                        </button>
                      </div>
                    </div>

                    <label className="grid gap-1 text-xs text-muted">
                      Целевой узел
                      <select
                        aria-label="Целевой узел стрелки"
                        value={activeTransition.to_node_id}
                        onChange={(e) =>
                          updateTransition(activeTransition.id, (t) => ({ ...t, to_node_id: e.target.value }))
                        }
                        className="field px-2.5 py-2 text-sm"
                      >
                        {recommendedTargets.length > 0 && (
                          <optgroup label={`Ход ${srcTurn + 1} (подходит)`}>
                            {recommendedTargets.map(({ node }) => (
                              <option key={node.id} value={node.id}>
                                {node.title} · {nodeBranchLabel(node)}
                              </option>
                            ))}
                          </optgroup>
                        )}
                        {otherTargets.length > 0 && (
                          <optgroup label="Другие ходы">
                            {otherTargets.map(({ node, turnNumber }) => (
                              <option key={node.id} value={node.id}>
                                Ход {turnNumber}: {node.title} · {nodeBranchLabel(node)}
                              </option>
                            ))}
                          </optgroup>
                        )}
                      </select>
                    </label>

                    {activeTransition.trigger.kind === "approach" && (
                      <div className={formGrid}>
                        <label className="grid gap-1 text-xs text-muted">
                          Триггер (подход исходного узла)
                          {srcTriggers.length > 0 ? (
                            <select
                              aria-label="Триггер стрелки (подход)"
                              value={activeTransition.trigger.approach_id}
                              onChange={(e) =>
                                updateTransition(activeTransition.id, (t) =>
                                  t.trigger.kind === "approach"
                                    ? { ...t, trigger: { ...t.trigger, approach_id: e.target.value } }
                                    : t,
                                )
                              }
                              className="field px-2.5 py-1.5 text-sm"
                            >
                              {!srcTriggers.some(
                                (opt) =>
                                  activeTransition.trigger.kind === "approach" &&
                                  opt.id === activeTransition.trigger.approach_id,
                              ) && (
                                <option value={activeTransition.trigger.approach_id}>
                                  {activeTransition.trigger.approach_id} (не найден в узле)
                                </option>
                              )}
                              {srcTriggers.map((opt) => (
                                <option key={opt.id} value={opt.id}>
                                  {opt.label}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              type="text"
                              value={activeTransition.trigger.approach_id}
                              onChange={(e) =>
                                updateTransition(activeTransition.id, (t) =>
                                  t.trigger.kind === "approach"
                                    ? { ...t, trigger: { ...t.trigger, approach_id: e.target.value } }
                                    : t,
                                )
                              }
                              className="field px-2.5 py-1.5 text-sm"
                            />
                          )}
                        </label>
                        <label className="grid gap-1 text-xs text-muted">
                          Исход
                          <select
                            aria-label="Исход стрелки"
                            value={activeTransition.trigger.outcome}
                            onChange={(e) =>
                              updateTransition(activeTransition.id, (t) =>
                                t.trigger.kind === "approach"
                                  ? {
                                      ...t,
                                      trigger: { ...t.trigger, outcome: e.target.value as "success" | "failure" },
                                    }
                                  : t,
                              )
                            }
                            className="field px-2.5 py-1.5 text-sm"
                          >
                            <option value="success">Успех (success)</option>
                            <option value="failure">Провал (failure)</option>
                          </select>
                        </label>
                      </div>
                    )}
                  </div>
                );
              })()}
            </div>
          ) : activeNode && activeNodeInfo ? (
            <div className="space-y-4">
              {/* Persistent Node Header */}
              <div className="flex flex-wrap items-start justify-between gap-2 border-b border-line pb-3">
                <div>
                  <span className="text-xs font-medium uppercase tracking-wide text-muted">
                    {KIND_LABELS[activeNode.kind]} · Ход {activeNodeInfo.turnNumber} · {activeNode.id}
                  </span>
                  <h3 className="font-heading text-lg text-ink">{activeNode.title}</h3>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    ref={assistantButtonRef}
                    type="button"
                    title={assistantOpen ? "Скрыть помощника и вернуть «Узлы и стрелки»" : "Обсудить выбранный узел с Помощником ИИ"}
                    aria-expanded={assistantOpen}
                    onClick={assistantOpen ? closeAssistantPanel : openAssistantPanel}
                    className={`btn px-2.5 py-1 text-xs ${assistantOpen ? "border-accent bg-accent/15" : ""}`}
                  >
                    Помощник ИИ
                  </button>
                  {playtest && (
                    <button
                      type="button"
                      onClick={() => playtest.start(activeNode)}
                      disabled={playtest.busy || Boolean(playtestBlocked)}
                      title={playtestBlocked ?? undefined}
                      className="btn btn-primary px-2.5 py-1 text-xs disabled:opacity-50"
                    >
                      Тестировать узел
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => handleDeleteNode(activeNode.id)}
                    className="btn px-2.5 py-1 text-xs text-bad"
                  >
                    Удалить узел
                  </button>
                </div>
              </div>
              {playtest && playtestBlocked && <p className="text-xs text-muted">{playtestBlocked}</p>}

              {/* Node Tabs */}
              <div className="flex flex-wrap gap-1.5 border-b border-line pb-2.5" role="tablist" aria-label="Разделы узла">
                {(
                  [
                    ["basic", activeNode.kind === "scene" ? "Сцена и задача" : "Поля узла"],
                    ...(activeNode.kind === "scene"
                      ? [
                          [
                            "approaches",
                            `Подходы и выходы (${activeNode.approaches.length})${
                              countMissingOutputs(activeNode, adventure.transitions) > 0 ? " ⚠" : ""
                            }`,
                          ],
                          ["npcs", `NPC (${activeNode.npc_ids.length})`],
                        ]
                      : []),
                    ["json", "JSON"],
                  ] as Array<[SceneTab, string]>
                ).map(([id, label]) => (
                    <button
                      key={id}
                      type="button"
                      role="tab"
                      aria-selected={activeTab === id}
                      onClick={() => setSceneTab(id)}
                      className={`btn px-3 py-1.5 text-xs ${
                        activeTab === id
                          ? "border-accent bg-accent/15 text-ink"
                          : "bg-raised text-ink-2"
                      }`}
                    >
                      {label}
                    </button>
                ))}
              </div>

              {/* Common / Basic Fields */}
              {activeTab === "json" && (
                <AdventureJsonEditor
                  key={jsonScope === "node" ? `node:${activeNode.id}` : "document"}
                  document={document}
                  node={activeNode}
                  source={observedSource}
                  scope={jsonScope}
                  drafts={jsonDrafts}
                  onScopeChange={setJsonScope}
                  onDraftsChange={updateJsonDrafts}
                  nodeGraphAnswers={graphEditAnswersByNode[activeNode.id]}
                  onNodeGraphAnswersChange={(next) => {
                    const updated = { ...graphEditAnswersByNode };
                    if (next && Object.keys(next.answers).length > 0) {
                      updated[activeNode.id] = next;
                    } else {
                      delete updated[activeNode.id];
                    }
                    changeGraphEditAnswersByNode(updated);
                  }}
                  onClearNodesGraphAnswers={(nodeIds) => {
                    if (nodeIds.length === 0) return;
                    const updated = { ...graphEditAnswersByNode };
                    let changed = false;
                    for (const id of nodeIds) {
                      if (Object.prototype.hasOwnProperty.call(updated, id)) {
                        delete updated[id];
                        changed = true;
                      }
                    }
                    if (changed) changeGraphEditAnswersByNode(updated);
                  }}
                  onAskAssistant={handleAskAssistantFromJson}
                  onChange={commitChange}
                />
              )}
              {activeTab === "basic" && (
                <div className="space-y-3 text-sm tf-tab-content">
                  <div className={activeNode.kind !== "opening" ? formGrid : "grid gap-2"}>
                    <label className="grid gap-1 text-xs text-muted">
                      Название узла
                      <input
                        type="text"
                        value={activeNode.title}
                        onChange={(e) => updateNode(activeNode.id, (n) => ({ ...n, title: e.target.value }))}
                        className="field px-2.5 py-1.5 text-sm"
                      />
                    </label>
                    {activeNode.kind !== "opening" && (
                      <label className="grid gap-1 text-xs text-muted">
                        Ход расположения
                        <select
                          value={activeNodeInfo.turnNumber}
                          onChange={(e) => handleMoveNodeTurn(activeNode.id, Number(e.target.value))}
                          className="field px-2.5 py-1.5 text-sm"
                        >
                          {adventure.turns
                            .filter((t) => t.number > 0)
                            .map((t) => (
                              <option key={t.number} value={t.number}>
                                Ход {t.number}
                              </option>
                            ))}
                        </select>
                      </label>
                    )}
                  </div>

                  <label className="grid gap-1 text-xs text-muted">
                    Описание (текст сцены)
                    <textarea
                      rows={3}
                      value={activeNode.description}
                      onChange={(e) => updateNode(activeNode.id, (n) => ({ ...n, description: e.target.value }))}
                      className="field px-2.5 py-1.5 text-sm"
                    />
                  </label>

                  {activeNode.kind === "scene" && (
                    <label className="grid gap-1 text-xs text-muted">
                      Контекст для свободных вопросов (interaction_context)
                      <textarea
                        rows={3}
                        value={activeNode.interaction_context ?? ""}
                        placeholder="Что можно безопасно показать по запросу: обстановка, знания NPC этой сцены, доступные документы. Без секретов и спойлеров."
                        onChange={(e) => {
                          const value = e.target.value;
                          updateNode(activeNode.id, (n) =>
                            n.kind === "scene" ? { ...n, interaction_context: value.trim() ? value : undefined } : n,
                          );
                        }}
                        className="field px-2.5 py-1.5 text-sm"
                      />
                      <span className="text-[11px] text-muted">
                        Необязательно. Помогает ассистенту отвечать на вопросы и осмотр без продвижения графа; не
                        заменяет улики и скрытые факты.
                      </span>
                    </label>
                  )}

                  {activeNode.kind !== "opening" && (
                    <label className="grid gap-1 text-xs text-muted">
                      Ветка
                      <select
                        value={activeNode.shared || !activeNode.branch_id ? "__shared__" : activeNode.branch_id}
                        onChange={(e) => {
                          const v = e.target.value;
                          updateNode(activeNode.id, (n) =>
                            v === "__shared__" ? { ...n, shared: true, branch_id: null } : { ...n, shared: false, branch_id: v },
                          );
                        }}
                        className="field px-2.5 py-1.5 text-sm"
                      >
                        <option value="__shared__">Общий узел</option>
                        {adventure.branches.map((b) => (
                          <option key={b.id} value={b.id}>
                            {b.title}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}

                  {activeNode.kind === "opening" && (
                    <div className="space-y-3">
                      <label className="grid gap-1 text-xs text-muted">
                        Завязка (hook)
                        <textarea
                          rows={2}
                          value={activeNode.hook}
                          onChange={(e) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "opening" ? { ...n, hook: e.target.value } : n,
                            )
                          }
                          className="field px-2.5 py-1.5 text-sm"
                        />
                      </label>
                      <label className="grid gap-1 text-xs text-muted">
                        Вопрос команде (team_prompt)
                        <input
                          type="text"
                          value={activeNode.team_prompt}
                          onChange={(e) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "opening" ? { ...n, team_prompt: e.target.value } : n,
                            )
                          }
                          className="field px-2.5 py-1.5 text-sm"
                        />
                      </label>
                      <label className="grid gap-1 text-xs text-muted">
                        Гид-NPC
                        <select
                          value={activeNode.guide_npc_id ?? ""}
                          onChange={(e) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "opening" ? { ...n, guide_npc_id: e.target.value || null } : n,
                            )
                          }
                          className="field px-2.5 py-1.5 text-sm"
                        >
                          <option value="">Без гида</option>
                          {world.npcs.map((npc) => (
                            <option key={npc.id} value={npc.id}>
                              {npc.title}
                            </option>
                          ))}
                        </select>
                      </label>
                      <OutcomeSlot
                        label="После старта (ready)"
                        fromNode={activeNode}
                        fromTurn={activeNodeInfo.turnNumber}
                        trigger={{ kind: "ready" }}
                        document={document}
                        allNodes={allNodes}
                        branchLabelOf={nodeBranchLabel}
                        onSelectTarget={(toNodeId) =>
                          commitChange(
                            upsertOutcomeTransition(document, {
                              fromNodeId: activeNode.id,
                              trigger: { kind: "ready" },
                              toNodeId,
                            }),
                          )
                        }
                        onCreateAndWire={(kind) => quickWireCreateNode(activeNode.id, { kind: "ready" }, kind)}
                        onInspectNode={(id) => selectNode(id)}
                        onInspectTransition={(trId) => setSelectedTransitionId(trId)}
                      />
                    </div>
                  )}

                  {activeNode.kind === "scene" && (
                    <div className="space-y-3">
                      <label className="grid gap-1 text-xs text-muted">
                        Ближайшая задача узла
                        <input
                          aria-label="Ближайшая задача узла"
                          type="text"
                          value={activeNode.objective}
                          onChange={(e) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "scene" ? { ...n, objective: e.target.value } : n,
                            )
                          }
                          className="field px-2.5 py-1.5 text-sm"
                        />
                      </label>

                      <div className="space-y-1.5 rounded-xl border border-line bg-raised p-2.5">
                        <span className="block text-xs font-medium text-ink">Локации сцены</span>
                        <div className="flex flex-wrap gap-2 text-xs">
                          {world.locations.map((loc) => {
                            const checked = activeNode.location_ids.includes(loc.id);
                            return (
                              <label key={loc.id} className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-2 py-1 text-ink">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={(e) =>
                                    updateNode(activeNode.id, (n) => {
                                      if (n.kind !== "scene") return n;
                                      const next = e.target.checked
                                        ? [...n.location_ids, loc.id]
                                        : n.location_ids.filter((id) => id !== loc.id);
                                      return { ...n, location_ids: next.length ? next : n.location_ids };
                                    })
                                  }
                                />
                                {loc.title}
                              </label>
                            );
                          })}
                        </div>
                      </div>

                      {countMissingOutputs(activeNode, adventure.transitions) > 0 && (
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-bad/40 bg-ember-bg/35 px-3 py-2 text-xs text-bad">
                          <span>
                            Не хватает переходов: {countMissingOutputs(activeNode, adventure.transitions)}
                          </span>
                          <button
                            type="button"
                            onClick={() => setSceneTab("approaches")}
                            className="btn px-2.5 py-1 text-xs text-ink"
                          >
                            Настроить в «Подходы и выходы» →
                          </button>
                        </div>
                      )}
                    </div>
                  )}

                  {activeNode.kind === "ending" && (
                    <div className="space-y-2 rounded-xl border border-line bg-raised p-3 text-xs">
                      <span className="block font-semibold text-ink">Входящие переходы в финал</span>
                      {(() => {
                        const incoming = adventure.transitions.filter((t) => t.to_node_id === activeNode.id);
                        if (incoming.length === 0) {
                          return <p className="text-bad">В этот финал пока не ведёт ни одна стрелка.</p>;
                        }
                        return (
                          <div className="flex flex-wrap gap-1.5">
                            {incoming.map((tr) => {
                              const src = allNodes.get(tr.from_node_id)?.node;
                              return (
                                <button
                                  key={tr.id}
                                  type="button"
                                  onClick={() => selectNode(tr.from_node_id, "approaches")}
                                  className="btn px-2 py-1 text-xs"
                                >
                                  {src?.title ?? tr.from_node_id}: {triggerLabel(tr.trigger, src)}
                                </button>
                              );
                            })}
                          </div>
                        );
                      })()}
                    </div>
                  )}
                </div>
              )}

              {/* NPC & Lines Section (for Opening directly or Scene via tab) */}
              {((activeNode.kind === "opening" && activeTab === "basic") || (activeNode.kind === "scene" && activeTab === "npcs")) && (
                <div className="space-y-3 rounded-xl border border-line bg-raised p-3 tf-tab-content">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-ink">NPC и реплики сцены</span>
                    {world.npcs.length > 0 && (
                      <button
                        type="button"
                        onClick={() =>
                          updateNode(activeNode.id, (n) => {
                            if (n.kind === "ending") return n;
                            const firstNpc = n.npc_ids[0] ?? world.npcs[0]?.id ?? "";
                            return { ...n, npc_lines: [...n.npc_lines, { npc_id: firstNpc, text: "" }] };
                          })
                        }
                        className="btn px-2 py-1 text-xs"
                      >
                        + Реплика NPC
                      </button>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2 text-xs">
                    {world.npcs.map((npc) => {
                      const checked = activeNode.npc_ids.includes(npc.id);
                      return (
                        <label key={npc.id} className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-2 py-1 text-ink">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) =>
                              updateNode(activeNode.id, (n) => {
                                if (n.kind === "ending") return n;
                                const nextIds = e.target.checked
                                  ? [...new Set([...n.npc_ids, npc.id])]
                                  : n.npc_ids.filter((id) => id !== npc.id);
                                return { ...n, npc_ids: nextIds };
                              })
                            }
                          />
                          {npc.title}
                        </label>
                      );
                    })}
                  </div>
                  {activeNode.npc_lines.length === 0 && (
                    <p className="text-xs text-muted">Реплики NPC не добавлены.</p>
                  )}
                  {activeNode.npc_lines.map((line, idx) => (
                    <div key={idx} className="space-y-1.5 rounded-lg border border-line bg-surface p-2 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <select
                          aria-label={`NPC реплики ${idx + 1}`}
                          value={line.npc_id}
                          onChange={(e) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "ending"
                                ? n
                                : {
                                    ...n,
                                    npc_lines: n.npc_lines.map((l, i) =>
                                      i === idx ? { ...l, npc_id: e.target.value } : l,
                                    ),
                                  },
                            )
                          }
                          className="field !w-auto px-2 py-1 text-xs"
                        >
                          {world.npcs.map((npc) => (
                            <option key={npc.id} value={npc.id}>
                              {npcTitles.get(npc.id) ?? npc.id}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          onClick={() =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "ending"
                                ? n
                                : { ...n, npc_lines: n.npc_lines.filter((_, i) => i !== idx) },
                            )
                          }
                          className="btn px-2 py-1 text-xs text-bad"
                        >
                          Удалить
                        </button>
                      </div>
                      <textarea
                        rows={2}
                        aria-label={`Текст реплики ${idx + 1}`}
                        value={line.text}
                        onChange={(e) =>
                          updateNode(activeNode.id, (n) =>
                            n.kind === "ending"
                              ? n
                              : {
                                  ...n,
                                  npc_lines: n.npc_lines.map((l, i) =>
                                    i === idx ? { ...l, text: e.target.value } : l,
                                  ),
                                },
                          )
                        }
                        className="field px-2 py-1 text-xs"
                      />
                    </div>
                  ))}
                </div>
              )}

              {/* Scene Approaches, Outcome Slots, Fallback & Unmatched */}
              {activeNode.kind === "scene" && activeTab === "approaches" && (
                <div className="space-y-4 tf-tab-content">
                  <div className="space-y-3 rounded-xl border border-line bg-raised p-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-ink">Подходы и проверки сложности</span>
                      <button
                        type="button"
                        onClick={() => {
                          const apId = slugifyId("ap", new Set(activeNode.approaches.map((a) => a.id)));
                          const nextAp: ApproachV2 = {
                            id: apId,
                            title: "Новый подход",
                            description: "Описание действия.",
                            location_ids: activeNode.location_ids,
                            requires: { mode: "all", predicates: [] },
                            check: { trait: "cha", difficulty: 11 },
                            on_success: [],
                            on_failure: [],
                          };
                          updateNode(activeNode.id, (n) =>
                            n.kind === "scene" ? { ...n, approaches: [...n.approaches, nextAp] } : n,
                          );
                        }}
                        className="btn px-2.5 py-1 text-xs"
                      >
                        + Подход
                      </button>
                    </div>

                    {activeNode.approaches.length === 0 && (
                      <p className="text-xs text-muted">
                        Пока нет подходов. Добавьте подход, чтобы задать проверки и стрелки ветвления.
                      </p>
                    )}

                    {/* Incoming failure transitions eligible for retry_of */}
                    {(() => {
                      const incomingFailureOptions = adventure.transitions
                        .filter(
                          (t) =>
                            t.to_node_id === activeNode.id &&
                            t.trigger.kind === "approach" &&
                            t.trigger.outcome === "failure",
                        )
                        .map((t) => {
                          const srcNode = allNodes.get(t.from_node_id)?.node;
                          if (!srcNode || srcNode.kind !== "scene" || t.trigger.kind !== "approach") {
                            return null;
                          }
                          const apId = t.trigger.approach_id;
                          const diff =
                            apId === "$improvised"
                              ? srcNode.fallback?.check.difficulty
                              : srcNode.approaches.find((a) => a.id === apId)?.check?.difficulty;
                          if (!diff) return null;
                          return {
                            key: `${srcNode.id}::${apId}`,
                            node_id: srcNode.id,
                            approach_id: apId,
                            difficulty: diff,
                            label: `${srcNode.title} → ${apId} (сл. ${diff})`,
                          };
                        })
                        .filter((item): item is NonNullable<typeof item> => item !== null);

                      return activeNode.approaches.map((ap, apIdx) => (
                        <div key={ap.id} className="space-y-2.5 rounded-lg border border-line bg-surface p-3 text-xs">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-semibold text-ink">
                              {ap.title} <span className="font-mono text-muted">({ap.id})</span>
                            </span>
                            <button
                              type="button"
                              onClick={() =>
                                commitChange({
                                  ...document,
                                  adventure: {
                                    ...adventure,
                                    turns: adventure.turns.map((turn) => ({
                                      ...turn,
                                      nodes: turn.nodes.map((node) =>
                                        node.id === activeNode.id && node.kind === "scene"
                                          ? {
                                              ...node,
                                              approaches: node.approaches.filter((a) => a.id !== ap.id),
                                            }
                                          : node,
                                      ),
                                    })),
                                    transitions: adventure.transitions.filter(
                                      (t) =>
                                        !(
                                          t.from_node_id === activeNode.id &&
                                          t.trigger.kind === "approach" &&
                                          t.trigger.approach_id === ap.id
                                        ),
                                    ),
                                  },
                                })
                              }
                              className="btn px-2 py-1 text-xs text-bad"
                            >
                              Удалить подход
                            </button>
                          </div>

                          <div className={formGrid}>
                            <label className="grid gap-1 text-muted">
                              Название подхода
                              <input
                                type="text"
                                aria-label={`Название подхода ${apIdx + 1}`}
                                value={ap.title}
                                onChange={(e) =>
                                  updateNode(activeNode.id, (n) =>
                                    n.kind === "scene"
                                      ? {
                                          ...n,
                                          approaches: n.approaches.map((item) =>
                                            item.id === ap.id ? { ...item, title: e.target.value } : item,
                                          ),
                                        }
                                      : n,
                                  )
                                }
                                className="field px-2 py-1 text-xs"
                              />
                            </label>
                            <label className="grid gap-1 text-muted">
                              Характеристика и сложность (0 = без броска)
                              <div className="flex gap-1.5">
                                <select
                                  aria-label={`Характеристика подхода ${apIdx + 1}`}
                                  value={ap.check?.trait ?? "cha"}
                                  disabled={!ap.check}
                                  onChange={(e) =>
                                    updateNode(activeNode.id, (n) =>
                                      n.kind === "scene"
                                        ? {
                                            ...n,
                                            approaches: n.approaches.map((item) =>
                                              item.id === ap.id && item.check
                                                ? { ...item, check: { ...item.check, trait: e.target.value } }
                                                : item,
                                            ),
                                          }
                                        : n,
                                    )
                                  }
                                  className="field min-w-0 flex-1 px-2 py-1 text-xs"
                                >
                                  {TRAITS.map((tr) => (
                                    <option key={tr.id} value={tr.id}>
                                      {tr.label}
                                    </option>
                                  ))}
                                </select>
                                <input
                                  type="number"
                                  min={0}
                                  max={40}
                                  aria-label={`Сложность подхода ${apIdx + 1}`}
                                  value={ap.check?.difficulty ?? 0}
                                  onChange={(e) => {
                                    const val = Number.parseInt(e.target.value || "0", 10) || 0;
                                    updateNode(activeNode.id, (n) =>
                                      n.kind === "scene"
                                        ? {
                                            ...n,
                                            approaches: n.approaches.map((item) =>
                                              item.id === ap.id
                                                ? val <= 0
                                                  ? { ...item, check: null, on_failure: [] }
                                                  : {
                                                      ...item,
                                                      check: {
                                                        trait: item.check?.trait ?? "cha",
                                                        difficulty: Math.min(40, val),
                                                      },
                                                    }
                                                : item,
                                            ),
                                          }
                                        : n,
                                    );
                                  }}
                                  className="field !w-16 px-2 py-1 text-xs"
                                />
                              </div>
                            </label>
                          </div>

                          <label className="grid gap-1 text-muted">
                            Описание подхода
                            <textarea
                              rows={2}
                              aria-label={`Описание подхода ${apIdx + 1}`}
                              value={ap.description}
                              onChange={(e) =>
                                updateNode(activeNode.id, (n) =>
                                  n.kind === "scene"
                                    ? {
                                        ...n,
                                        approaches: n.approaches.map((item) =>
                                          item.id === ap.id ? { ...item, description: e.target.value } : item,
                                        ),
                                      }
                                    : n,
                                )
                              }
                              className="field px-2 py-1 text-xs"
                            />
                          </label>

                          <label className="grid gap-1 text-muted">
                            Явный триггер заявки (activation)
                            <textarea
                              rows={2}
                              placeholder="Какая заявка считается попыткой этого подхода, а что — лишь вопросом, осмотром или разговором. Пусто — мастер опирается на описание."
                              aria-label={`Триггер заявки подхода ${apIdx + 1}`}
                              value={ap.activation ?? ""}
                              onChange={(e) => {
                                const value = e.target.value;
                                updateNode(activeNode.id, (n) =>
                                  n.kind === "scene"
                                    ? {
                                        ...n,
                                        approaches: n.approaches.map((item) =>
                                          item.id === ap.id
                                            ? { ...item, activation: value.trim() ? value : undefined }
                                            : item,
                                        ),
                                      }
                                    : n,
                                );
                              }}
                              className="field px-2 py-1 text-xs"
                            />
                            <span className="text-[11px] text-muted">
                              Необязательно. Отделяет попытку продвинуть сюжет от свободного чтения и разговора с NPC.
                            </span>
                          </label>

                          {(incomingFailureOptions.length > 0 || ap.retry_of) && (
                            <label className="grid gap-1 text-muted">
                              Повтор проваленного подхода (retry_of — требует более высокую сложность)
                              <select
                                aria-label={`Повтор для подхода ${apIdx + 1}`}
                                value={ap.retry_of ? `${ap.retry_of.node_id}::${ap.retry_of.approach_id}` : ""}
                                onChange={(e) => {
                                  const rawVal = e.target.value;
                                  const chosen = incomingFailureOptions.find((opt) => opt.key === rawVal);
                                  updateNode(activeNode.id, (n) =>
                                    n.kind === "scene"
                                      ? {
                                          ...n,
                                          approaches: n.approaches.map((item) => {
                                            if (item.id !== ap.id) return item;
                                            if (!chosen) return { ...item, retry_of: null };
                                            const minDiff = Math.min(40, chosen.difficulty + 1);
                                            const nextDiff =
                                              item.check && item.check.difficulty > chosen.difficulty
                                                ? item.check.difficulty
                                                : minDiff;
                                            return {
                                              ...item,
                                              retry_of: {
                                                node_id: chosen.node_id,
                                                approach_id: chosen.approach_id,
                                              },
                                              check: {
                                                trait: item.check?.trait ?? "cha",
                                                difficulty: nextDiff,
                                              },
                                            };
                                          }),
                                        }
                                      : n,
                                  );
                                }}
                                className="field px-2 py-1 text-xs"
                              >
                                <option value="">Не является повтором</option>
                                {ap.retry_of &&
                                  !incomingFailureOptions.some(
                                    (opt) =>
                                      opt.key === `${ap.retry_of?.node_id}::${ap.retry_of?.approach_id}`,
                                  ) && (
                                    <option value={`${ap.retry_of.node_id}::${ap.retry_of.approach_id}`}>
                                      {ap.retry_of.node_id} → {ap.retry_of.approach_id} (не на ветке провала)
                                    </option>
                                  )}
                                {incomingFailureOptions.map((opt) => (
                                  <option key={opt.key} value={opt.key}>
                                    {opt.label}
                                  </option>
                                ))}
                              </select>
                            </label>
                          )}

                          <ConditionEditor
                            label="Условия доступа (requires)"
                            condition={ap.requires}
                            document={document}
                            onChange={(nextRequires) =>
                              updateNode(activeNode.id, (n) =>
                                n.kind === "scene"
                                  ? {
                                      ...n,
                                      approaches: n.approaches.map((item) =>
                                        item.id === ap.id ? { ...item, requires: nextRequires } : item,
                                      ),
                                    }
                                  : n,
                              )
                            }
                          />

                          <EffectsEditor
                            label="Последствия успеха"
                            effects={ap.on_success}
                            document={document}
                            onChange={(nextEffects) =>
                              updateNode(activeNode.id, (n) =>
                                n.kind === "scene"
                                  ? {
                                      ...n,
                                      approaches: n.approaches.map((item) =>
                                        item.id === ap.id ? { ...item, on_success: nextEffects } : item,
                                      ),
                                    }
                                  : n,
                              )
                            }
                          />

                          {ap.check && (
                            <EffectsEditor
                              label="Последствия провала"
                              effects={ap.on_failure}
                              document={document}
                              onChange={(nextEffects) =>
                                updateNode(activeNode.id, (n) =>
                                  n.kind === "scene"
                                    ? {
                                        ...n,
                                        approaches: n.approaches.map((item) =>
                                          item.id === ap.id ? { ...item, on_failure: nextEffects } : item,
                                        ),
                                      }
                                    : n,
                                )
                              }
                            />
                          )}

                          {/* Direct outcome wiring slots */}
                          <div className="space-y-1.5 pt-1">
                            <OutcomeSlot
                              label="При успехе →"
                              fromNode={activeNode}
                              fromTurn={activeNodeInfo.turnNumber}
                              trigger={{ kind: "approach", approach_id: ap.id, outcome: "success" }}
                              document={document}
                              allNodes={allNodes}
                              branchLabelOf={nodeBranchLabel}
                              onSelectTarget={(toNodeId) =>
                                commitChange(
                                  upsertOutcomeTransition(document, {
                                    fromNodeId: activeNode.id,
                                    trigger: { kind: "approach", approach_id: ap.id, outcome: "success" },
                                    toNodeId,
                                  }),
                                )
                              }
                              onCreateAndWire={(kind) =>
                                quickWireCreateNode(
                                  activeNode.id,
                                  { kind: "approach", approach_id: ap.id, outcome: "success" },
                                  kind,
                                )
                              }
                              onInspectNode={(id) => selectNode(id)}
                              onInspectTransition={(trId) => setSelectedTransitionId(trId)}
                            />
                            {ap.check && (
                              <OutcomeSlot
                                label="При провале →"
                                fromNode={activeNode}
                                fromTurn={activeNodeInfo.turnNumber}
                                trigger={{ kind: "approach", approach_id: ap.id, outcome: "failure" }}
                                document={document}
                                allNodes={allNodes}
                                branchLabelOf={nodeBranchLabel}
                                onSelectTarget={(toNodeId) =>
                                  commitChange(
                                    upsertOutcomeTransition(document, {
                                      fromNodeId: activeNode.id,
                                      trigger: { kind: "approach", approach_id: ap.id, outcome: "failure" },
                                      toNodeId,
                                    }),
                                  )
                                }
                                onCreateAndWire={(kind) =>
                                  quickWireCreateNode(
                                    activeNode.id,
                                    { kind: "approach", approach_id: ap.id, outcome: "failure" },
                                    kind,
                                  )
                                }
                                onInspectNode={(id) => selectNode(id)}
                                onInspectTransition={(trId) => setSelectedTransitionId(trId)}
                              />
                            )}
                          </div>
                        </div>
                      ));
                    })()}
                  </div>

                  {/* Fallback ($improvised) */}
                  <div className="space-y-2 rounded-xl border border-line bg-raised p-3 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-ink">Импровизация игроков ($improvised)</span>
                      <button
                        type="button"
                        onClick={() =>
                          updateNode(activeNode.id, (n) => {
                            if (n.kind !== "scene") return n;
                            return n.fallback
                              ? { ...n, fallback: null }
                              : {
                                  ...n,
                                  fallback: {
                                    description: "Неожиданное, но разумное решение игроков.",
                                    check: { trait: "wis", difficulty: 13 },
                                    on_success: [],
                                    on_failure: [],
                                  },
                                };
                          })
                        }
                        className="btn px-2 py-1 text-xs"
                      >
                        {activeNode.fallback ? "Отключить fallback" : "Включить fallback"}
                      </button>
                    </div>
                    {activeNode.fallback && (
                      <div className="space-y-2">
                        <div className={formGrid}>
                          <label className="grid gap-1 text-muted">
                            Характеристика ($improvised)
                            <select
                              value={activeNode.fallback.check.trait}
                              onChange={(e) =>
                                updateNode(activeNode.id, (n) =>
                                  n.kind === "scene" && n.fallback
                                    ? {
                                        ...n,
                                        fallback: {
                                          ...n.fallback,
                                          check: { ...n.fallback.check, trait: e.target.value },
                                        },
                                      }
                                    : n,
                                )
                              }
                              className="field px-2 py-1 text-xs"
                            >
                              {TRAITS.map((tr) => (
                                <option key={tr.id} value={tr.id}>
                                  {tr.label}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="grid gap-1 text-muted">
                            Сложность ($improvised)
                            <input
                              type="number"
                              min={1}
                              max={40}
                              value={activeNode.fallback.check.difficulty}
                              onChange={(e) =>
                                updateNode(activeNode.id, (n) =>
                                  n.kind === "scene" && n.fallback
                                    ? {
                                        ...n,
                                        fallback: {
                                          ...n.fallback,
                                          check: {
                                            ...n.fallback.check,
                                            difficulty: Math.max(
                                              1,
                                              Math.min(40, Number.parseInt(e.target.value || "10", 10) || 10),
                                            ),
                                          },
                                        },
                                      }
                                    : n,
                                )
                              }
                              className="field px-2 py-1 text-xs"
                            />
                          </label>
                        </div>
                        <textarea
                          rows={2}
                          value={activeNode.fallback.description}
                          onChange={(e) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "scene" && n.fallback
                                ? { ...n, fallback: { ...n.fallback, description: e.target.value } }
                                : n,
                            )
                          }
                          className="field px-2 py-1 text-xs"
                        />
                        <EffectsEditor
                          label="Успех $improvised"
                          effects={activeNode.fallback.on_success}
                          document={document}
                          onChange={(next) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "scene" && n.fallback
                                ? { ...n, fallback: { ...n.fallback, on_success: next } }
                                : n,
                            )
                          }
                        />
                        <EffectsEditor
                          label="Провал $improvised"
                          effects={activeNode.fallback.on_failure}
                          document={document}
                          onChange={(next) =>
                            updateNode(activeNode.id, (n) =>
                              n.kind === "scene" && n.fallback
                                ? { ...n, fallback: { ...n.fallback, on_failure: next } }
                                : n,
                            )
                          }
                        />
                        <OutcomeSlot
                          label="$improvised · успех →"
                          fromNode={activeNode}
                          fromTurn={activeNodeInfo.turnNumber}
                          trigger={{ kind: "approach", approach_id: "$improvised", outcome: "success" }}
                          document={document}
                          allNodes={allNodes}
                          branchLabelOf={nodeBranchLabel}
                          onSelectTarget={(toNodeId) =>
                            commitChange(
                              upsertOutcomeTransition(document, {
                                fromNodeId: activeNode.id,
                                trigger: { kind: "approach", approach_id: "$improvised", outcome: "success" },
                                toNodeId,
                              }),
                            )
                          }
                          onCreateAndWire={(kind) =>
                            quickWireCreateNode(
                              activeNode.id,
                              { kind: "approach", approach_id: "$improvised", outcome: "success" },
                              kind,
                            )
                          }
                          onInspectNode={(id) => selectNode(id)}
                          onInspectTransition={(trId) => setSelectedTransitionId(trId)}
                        />
                        <OutcomeSlot
                          label="$improvised · провал →"
                          fromNode={activeNode}
                          fromTurn={activeNodeInfo.turnNumber}
                          trigger={{ kind: "approach", approach_id: "$improvised", outcome: "failure" }}
                          document={document}
                          allNodes={allNodes}
                          branchLabelOf={nodeBranchLabel}
                          onSelectTarget={(toNodeId) =>
                            commitChange(
                              upsertOutcomeTransition(document, {
                                fromNodeId: activeNode.id,
                                trigger: { kind: "approach", approach_id: "$improvised", outcome: "failure" },
                                toNodeId,
                              }),
                            )
                          }
                          onCreateAndWire={(kind) =>
                            quickWireCreateNode(
                              activeNode.id,
                              { kind: "approach", approach_id: "$improvised", outcome: "failure" },
                              kind,
                            )
                          }
                          onInspectNode={(id) => selectNode(id)}
                          onInspectTransition={(trId) => setSelectedTransitionId(trId)}
                        />
                      </div>
                    )}
                  </div>

                  {/* Unmatched ($unmatched) */}
                  <div className="space-y-2 rounded-xl border border-line bg-raised p-3 text-xs">
                    <span className="font-semibold text-ink">Неподходящая заявка ($unmatched)</span>
                    <textarea
                      rows={2}
                      value={activeNode.unmatched.description}
                      onChange={(e) =>
                        updateNode(activeNode.id, (n) =>
                          n.kind === "scene"
                            ? { ...n, unmatched: { ...n.unmatched, description: e.target.value } }
                            : n,
                        )
                      }
                      className="field px-2 py-1 text-xs"
                    />
                    <EffectsEditor
                      label="Последствия $unmatched"
                      effects={activeNode.unmatched.on_failure}
                      document={document}
                      onChange={(next) =>
                        updateNode(activeNode.id, (n) =>
                          n.kind === "scene"
                            ? { ...n, unmatched: { ...n.unmatched, on_failure: next } }
                            : n,
                        )
                      }
                    />
                    <OutcomeSlot
                      label="$unmatched · провал →"
                      fromNode={activeNode}
                      fromTurn={activeNodeInfo.turnNumber}
                      trigger={{ kind: "approach", approach_id: "$unmatched", outcome: "failure" }}
                      document={document}
                      allNodes={allNodes}
                      branchLabelOf={nodeBranchLabel}
                      onSelectTarget={(toNodeId) =>
                        commitChange(
                          upsertOutcomeTransition(document, {
                            fromNodeId: activeNode.id,
                            trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" },
                            toNodeId,
                          }),
                        )
                      }
                      onCreateAndWire={(kind) =>
                        quickWireCreateNode(
                          activeNode.id,
                          { kind: "approach", approach_id: "$unmatched", outcome: "failure" },
                          kind,
                        )
                      }
                      onInspectNode={(id) => selectNode(id)}
                      onInspectTransition={(trId) => setSelectedTransitionId(trId)}
                    />
                  </div>
                </div>
              )}
            </div>
          ) : null}
        </section>
      </div>
    </section>
  );
}
