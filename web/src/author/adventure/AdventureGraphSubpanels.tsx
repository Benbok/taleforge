import { useState } from "react";
import type {
  AdventureDocumentV2,
  Condition,
  EffectV2,
  StoryNodeV2,
  TransitionTriggerV2,
  TransitionV2,
} from "./adventureDocument";
import {
  sameTrigger,
  slugifyId,
  triggerLabel,
} from "./adventureGraphHelpers";

export function EffectsEditor({
  label,
  effects,
  document,
  onChange,
}: {
  label: string;
  effects: EffectV2[];
  document: AdventureDocumentV2;
  onChange: (next: EffectV2[]) => void;
}) {
  const { world, adventure } = document;

  function targetOptions(kind: EffectV2["kind"]) {
    switch (kind) {
      case "reveal_clue":
        return adventure.clues;
      case "open_passage":
        return world.passages;
      case "give_item":
        return world.items;
      case "change_npc_attitude":
        return world.npcs;
    }
  }

  function addEffect() {
    const firstClue = adventure.clues[0]?.id;
    const firstPassage = world.passages[0]?.id;
    const firstItem = world.items[0]?.id;
    const firstNpc = world.npcs[0]?.id;
    let nextEffect: EffectV2 | null = null;
    if (firstClue) nextEffect = { kind: "reveal_clue", target_id: firstClue };
    else if (firstPassage) nextEffect = { kind: "open_passage", target_id: firstPassage };
    else if (firstItem) nextEffect = { kind: "give_item", target_id: firstItem };
    else if (firstNpc) nextEffect = { kind: "change_npc_attitude", target_id: firstNpc, delta: 1 };
    if (nextEffect) onChange([...effects, nextEffect]);
  }

  return (
    <div className="space-y-2 rounded-lg border border-line bg-surface p-2.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-ink">{label}</span>
        <button type="button" onClick={addEffect} className="btn px-2 py-1 text-xs">
          + Последствие
        </button>
      </div>
      {effects.length === 0 && <p className="text-xs text-muted">Без изменений состояния</p>}
      {effects.map((eff, idx) => {
        const opts = targetOptions(eff.kind);
        return (
          <div key={idx} className="flex flex-wrap items-center gap-2 text-xs">
            <select
              aria-label={`${label}: тип ${idx + 1}`}
              value={eff.kind}
              onChange={(e) => {
                const nextKind = e.target.value as EffectV2["kind"];
                const nextTarget = targetOptions(nextKind)[0]?.id ?? "";
                const updated: EffectV2 =
                  nextKind === "change_npc_attitude"
                    ? { kind: nextKind, target_id: nextTarget, delta: 1 }
                    : { kind: nextKind, target_id: nextTarget };
                onChange(effects.map((item, i) => (i === idx ? updated : item)));
              }}
              className="field !w-auto px-2 py-1 text-xs"
            >
              <option value="open_passage">Открыть проход</option>
              <option value="reveal_clue">Раскрыть улику</option>
              <option value="give_item">Передать предмет</option>
              <option value="change_npc_attitude">Отношение NPC</option>
            </select>
            <select
              aria-label={`${label}: цель ${idx + 1}`}
              value={eff.target_id}
              onChange={(e) =>
                onChange(effects.map((item, i) => (i === idx ? { ...item, target_id: e.target.value } : item)))
              }
              className="field min-w-36 flex-1 px-2 py-1 text-xs"
            >
              {opts.length === 0 && <option value="">Нет доступных целей</option>}
              {opts.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.title} ({o.id})
                </option>
              ))}
            </select>
            {eff.kind === "change_npc_attitude" && (
              <input
                type="number"
                aria-label={`${label}: delta ${idx + 1}`}
                value={eff.delta ?? 0}
                onChange={(e) =>
                  onChange(
                    effects.map((item, i) =>
                      i === idx ? { ...item, delta: Number.parseInt(e.target.value || "0", 10) || 0 } : item,
                    ),
                  )
                }
                className="field !w-16 px-2 py-1 text-xs"
              />
            )}
            <button
              type="button"
              onClick={() => onChange(effects.filter((_, i) => i !== idx))}
              className="btn px-2 py-1 text-xs text-bad"
            >
              Удалить
            </button>
          </div>
        );
      })}
    </div>
  );
}

export function ConditionEditor({
  label,
  condition,
  document,
  onChange,
}: {
  label: string;
  condition: Condition;
  document: AdventureDocumentV2;
  onChange: (next: Condition) => void;
}) {
  const { world, adventure } = document;

  function targetOptions(kind: Condition["predicates"][number]["kind"]) {
    switch (kind) {
      case "clue_revealed":
        return adventure.clues;
      case "passage_open":
        return world.passages;
      case "party_has_item":
        return world.items;
      case "npc_attitude_at_least":
        return world.npcs;
    }
  }

  function addPredicate() {
    const clue = adventure.clues[0]?.id;
    const item = world.items[0]?.id;
    const passage = world.passages[0]?.id;
    const npc = world.npcs[0]?.id;
    let nextPred: Condition["predicates"][number] | null = null;
    if (clue) nextPred = { kind: "clue_revealed", target_id: clue };
    else if (item) nextPred = { kind: "party_has_item", target_id: item };
    else if (passage) nextPred = { kind: "passage_open", target_id: passage };
    else if (npc) nextPred = { kind: "npc_attitude_at_least", target_id: npc, at_least: 1 };
    if (nextPred) {
      onChange({ ...condition, predicates: [...condition.predicates, nextPred] });
    }
  }

  return (
    <div className="space-y-2 rounded-lg border border-line bg-surface p-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-medium text-ink">{label}</span>
        <div className="flex items-center gap-2">
          {condition.predicates.length > 1 && (
            <select
              aria-label={`${label}: режим`}
              value={condition.mode}
              onChange={(e) => onChange({ ...condition, mode: e.target.value as "all" | "any" })}
              className="field !w-auto px-2 py-1 text-xs"
            >
              <option value="all">Все условия (AND)</option>
              <option value="any">Хотя бы одно (OR)</option>
            </select>
          )}
          <button type="button" onClick={addPredicate} className="btn px-2 py-1 text-xs">
            + Условие
          </button>
        </div>
      </div>
      {condition.predicates.length === 0 && (
        <p className="text-xs text-muted">Доступен всегда без предварительных условий</p>
      )}
      {condition.predicates.map((pred, idx) => {
        const opts = targetOptions(pred.kind);
        return (
          <div key={idx} className="flex flex-wrap items-center gap-2 text-xs">
            <select
              aria-label={`${label}: тип ${idx + 1}`}
              value={pred.kind}
              onChange={(e) => {
                const nextKind = e.target.value as Condition["predicates"][number]["kind"];
                const nextTarget = targetOptions(nextKind)[0]?.id ?? "";
                const nextPred: Condition["predicates"][number] =
                  nextKind === "npc_attitude_at_least"
                    ? { kind: nextKind, target_id: nextTarget, at_least: 1 }
                    : { kind: nextKind, target_id: nextTarget };
                onChange({
                  ...condition,
                  predicates: condition.predicates.map((p, i) => (i === idx ? nextPred : p)),
                });
              }}
              className="field !w-auto px-2 py-1 text-xs"
            >
              <option value="clue_revealed">Известна улика</option>
              <option value="party_has_item">Есть предмет</option>
              <option value="passage_open">Открыт проход</option>
              <option value="npc_attitude_at_least">Отношение NPC &ge;</option>
            </select>
            <select
              aria-label={`${label}: цель ${idx + 1}`}
              value={pred.target_id}
              onChange={(e) =>
                onChange({
                  ...condition,
                  predicates: condition.predicates.map((p, i) =>
                    i === idx ? { ...p, target_id: e.target.value } : p,
                  ),
                })
              }
              className="field min-w-36 flex-1 px-2 py-1 text-xs"
            >
              {opts.length === 0 && <option value="">Нет доступных целей</option>}
              {opts.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.title} ({o.id})
                </option>
              ))}
            </select>
            {pred.kind === "npc_attitude_at_least" && (
              <input
                type="number"
                aria-label={`${label}: порог ${idx + 1}`}
                value={pred.at_least ?? 1}
                onChange={(e) =>
                  onChange({
                    ...condition,
                    predicates: condition.predicates.map((p, i) =>
                      i === idx ? { ...p, at_least: Number.parseInt(e.target.value || "0", 10) || 0 } : p,
                    ),
                  })
                }
                className="field !w-16 px-2 py-1 text-xs"
              />
            )}
            <button
              type="button"
              onClick={() => {
                const rest = condition.predicates.filter((_, i) => i !== idx);
                onChange({
                  mode: rest.length === 0 ? "all" : condition.mode,
                  predicates: rest,
                });
              }}
              className="btn px-2 py-1 text-xs text-bad"
            >
              Удалить
            </button>
          </div>
        );
      })}
    </div>
  );
}

export function OutcomeSlot({
  label,
  fromNode,
  fromTurn,
  trigger,
  document,
  allNodes,
  branchLabelOf,
  onSelectTarget,
  onCreateAndWire,
  onInspectNode,
  onInspectTransition,
}: {
  label: string;
  fromNode: StoryNodeV2;
  fromTurn: number;
  trigger: TransitionTriggerV2;
  document: AdventureDocumentV2;
  allNodes: Map<string, { node: StoryNodeV2; turnNumber: number }>;
  branchLabelOf: (node: StoryNodeV2) => string;
  onSelectTarget: (toNodeId: string) => void;
  onCreateAndWire: (kind: "scene" | "ending") => void;
  onInspectNode: (nodeId: string) => void;
  onInspectTransition: (transitionId: string) => void;
}) {
  const existing: TransitionV2 | undefined = document.adventure.transitions.find(
    (t) => t.from_node_id === fromNode.id && sameTrigger(t.trigger, trigger),
  );
  const nextTurn = fromTurn + 1;
  const candidates = [...allNodes.values()].filter((x) => x.turnNumber > 0 && x.node.id !== fromNode.id);
  const nextTurnNodes = candidates.filter((x) => x.turnNumber === nextTurn);
  const otherNodes = candidates.filter((x) => x.turnNumber !== nextTurn);
  const missing = !existing;
  const wrongTurn = Boolean(
    existing && (allNodes.get(existing.to_node_id)?.turnNumber ?? -1) !== nextTurn,
  );

  return (
    <div
      className={`flex flex-wrap items-center gap-2 rounded-lg border px-2.5 py-2 text-xs ${
        missing || wrongTurn
          ? "border-bad/50 bg-ember-bg/35"
          : "border-line bg-surface"
      }`}
    >
      <span className="min-w-28 font-medium text-ink">
        {label}
        {missing && <span className="ml-1 text-bad">· не задан</span>}
        {wrongTurn && <span className="ml-1 text-bad">· не ход {nextTurn}</span>}
      </span>
      <select
        aria-label={`${triggerLabel(trigger, fromNode)}: куда ведёт`}
        value={existing?.to_node_id ?? ""}
        onChange={(e) => onSelectTarget(e.target.value)}
        className="field min-w-44 flex-1 px-2 py-1 text-xs"
      >
        <option value="">— Выберите узел (ход {nextTurn}) —</option>
        {nextTurnNodes.length > 0 && (
          <optgroup label={`Ход ${nextTurn} (подходит)`}>
            {nextTurnNodes.map(({ node }) => (
              <option key={node.id} value={node.id}>
                {node.title} · {branchLabelOf(node)}
              </option>
            ))}
          </optgroup>
        )}
        {otherNodes.length > 0 && (
          <optgroup label="Другие ходы">
            {otherNodes.map(({ node, turnNumber }) => (
              <option key={node.id} value={node.id}>
                Ход {turnNumber}: {node.title} · {branchLabelOf(node)}
              </option>
            ))}
          </optgroup>
        )}
      </select>
      <button
        type="button"
        onClick={() => onCreateAndWire("scene")}
        className="btn px-2 py-1 text-xs"
        title={`Создать сцену на ходу ${nextTurn} и привязать`}
      >
        + Сцена
      </button>
      <button
        type="button"
        onClick={() => onCreateAndWire("ending")}
        className="btn px-2 py-1 text-xs"
        title={`Создать финал на ходу ${nextTurn} и привязать`}
      >
        + Финал
      </button>
      {existing && (
        <>
          <button
            type="button"
            onClick={() => onInspectNode(existing.to_node_id)}
            className="btn px-2 py-1 text-xs text-accent"
            title="Открыть целевой узел"
          >
            К узлу →
          </button>
          <button
            type="button"
            onClick={() => onInspectTransition(existing.id)}
            className="btn px-2 py-1 text-xs"
            title="Настроить стрелку"
          >
            Стрелка
          </button>
        </>
      )}
    </div>
  );
}

export function WorldQuickPanel({
  document,
  onChange,
}: {
  document: AdventureDocumentV2;
  onChange: (next: AdventureDocumentV2) => void;
}) {
  const [tab, setTab] = useState<"locations" | "npcs" | "clues" | "items" | "passages">("npcs");
  const [title, setTitle] = useState("");
  const [desc, setDesc] = useState("");
  const [locId, setLocId] = useState(document.world.locations[0]?.id ?? "");
  const [fromLoc, setFromLoc] = useState(document.world.locations[0]?.id ?? "");
  const [toLoc, setToLoc] = useState(document.world.locations[0]?.id ?? "");
  const [role, setRole] = useState("");

  const { world, adventure } = document;

  function handleAdd(e: React.FormEvent) {
    e.preventDefault();
    const cleanTitle = title.trim();
    if (!cleanTitle) return;
    const cleanDesc = desc.trim() || cleanTitle;

    if (tab === "locations") {
      const id = slugifyId("loc", new Set(world.locations.map((l) => l.id)));
      onChange({
        ...document,
        world: {
          ...world,
          locations: [...world.locations, { id, title: cleanTitle, description: cleanDesc, features: [] }],
        },
      });
    } else if (tab === "npcs") {
      const id = slugifyId("npc", new Set(world.npcs.map((n) => n.id)));
      const targetLoc = locId || world.locations[0]?.id || "";
      if (!targetLoc) return;
      onChange({
        ...document,
        world: {
          ...world,
          npcs: [
            ...world.npcs,
            {
              id,
              title: cleanTitle,
              description: cleanDesc,
              location_id: targetLoc,
              role: role.trim() || undefined,
              motives: [],
              attitude: 0,
              known_fact_ids: [],
            },
          ],
        },
      });
    } else if (tab === "clues") {
      const factId = slugifyId("fact", new Set(adventure.facts.map((f) => f.id)));
      const clueId = slugifyId("clue", new Set(adventure.clues.map((c) => c.id)));
      onChange({
        ...document,
        adventure: {
          ...adventure,
          facts: [...adventure.facts, { id: factId, title: cleanTitle, description: cleanDesc }],
          clues: [
            ...adventure.clues,
            { id: clueId, title: cleanTitle, description: cleanDesc, fact_id: factId, sources: [] },
          ],
        },
      });
    } else if (tab === "items") {
      const id = slugifyId("item", new Set(world.items.map((it) => it.id)));
      const targetLoc = locId || world.locations[0]?.id || "";
      if (!targetLoc) return;
      onChange({
        ...document,
        world: {
          ...world,
          items: [
            ...world.items,
            { id, title: cleanTitle, description: cleanDesc, location_id: targetLoc, hidden: false },
          ],
        },
      });
    } else if (tab === "passages") {
      const id = slugifyId("pass", new Set(world.passages.map((p) => p.id)));
      const a = fromLoc || world.locations[0]?.id || "";
      const b = toLoc || world.locations[0]?.id || "";
      if (!a || !b) return;
      onChange({
        ...document,
        world: {
          ...world,
          passages: [
            ...world.passages,
            { id, title: cleanTitle, description: cleanDesc, from: a, to: b, open: false },
          ],
        },
      });
    }

    setTitle("");
    setDesc("");
    setRole("");
  }

  return (
    <div className="space-y-3 rounded-xl border border-line bg-raised p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-semibold text-ink">Справочники мира и улик</span>
        <div className="flex flex-wrap gap-1.5">
          {(
            [
              ["npcs", `NPC (${world.npcs.length})`],
              ["locations", `Локации (${world.locations.length})`],
              ["clues", `Улики (${adventure.clues.length})`],
              ["items", `Предметы (${world.items.length})`],
              ["passages", `Проходы (${world.passages.length})`],
            ] as const
          ).map(([id, text]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`btn px-2.5 py-1 text-xs ${tab === id ? "border-accent bg-accent/15 text-ink" : ""}`}
            >
              {text}
            </button>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap gap-1.5">
        {tab === "locations" &&
          world.locations.map((l) => (
            <span key={l.id} className="rounded-lg border border-line bg-surface px-2 py-1 text-ink">
              {l.title} <span className="text-muted">({l.id})</span>
            </span>
          ))}
        {tab === "npcs" &&
          world.npcs.map((n) => (
            <span key={n.id} className="rounded-lg border border-line bg-surface px-2 py-1 text-ink">
              {n.title}
              {n.role ? ` · ${n.role}` : ""} <span className="text-muted">({n.id})</span>
            </span>
          ))}
        {tab === "clues" && (
          <>
            {adventure.clues.map((c) => {
              const revealedAtStart = adventure.initial_state.revealed_clue_ids.includes(c.id);
              return (
                <span key={c.id} className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-2 py-1 text-ink">
                  {c.title} <span className="text-muted">({c.id})</span>
                  <button
                    type="button"
                    onClick={() =>
                      onChange({
                        ...document,
                        adventure: {
                          ...adventure,
                          initial_state: {
                            ...adventure.initial_state,
                            revealed_clue_ids: revealedAtStart
                              ? adventure.initial_state.revealed_clue_ids.filter((id) => id !== c.id)
                              : [...adventure.initial_state.revealed_clue_ids, c.id],
                          },
                        },
                      })
                    }
                    className={`rounded px-1.5 py-0.5 text-[11px] ${
                      revealedAtStart ? "bg-patina/25 text-ink" : "border border-line text-muted"
                    }`}
                    title="Отметить как известную с самого старта или раскрывайте её через последствия подходов"
                  >
                    {revealedAtStart ? "На старте" : "Через сцену"}
                  </button>
                </span>
              );
            })}
            {adventure.clues.length === 0 && (
              <span className="text-muted">Улик пока нет — добавьте ниже и привяжите к подходу через «Раскрыть улику».</span>
            )}
          </>
        )}
        {tab === "items" &&
          world.items.map((it) => (
            <span key={it.id} className="rounded-lg border border-line bg-surface px-2 py-1 text-ink">
              {it.title} <span className="text-muted">({it.id})</span>
            </span>
          ))}
        {tab === "passages" &&
          world.passages.map((p) => (
            <span key={p.id} className="rounded-lg border border-line bg-surface px-2 py-1 text-ink">
              {p.title} ({p.from} → {p.to})
            </span>
          ))}
      </div>

      <form onSubmit={handleAdd} className="grid gap-2 border-t border-line pt-2 sm:grid-cols-2 lg:grid-cols-4">
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="Название"
          aria-label="Название новой сущности мира"
          className="field px-2.5 py-1.5 text-xs"
        />
        <input
          type="text"
          value={desc}
          onChange={(e) => setDesc(e.target.value)}
          placeholder="Короткое описание"
          aria-label="Описание новой сущности мира"
          className="field px-2.5 py-1.5 text-xs"
        />
        {(tab === "npcs" || tab === "items") && (
          <select
            aria-label="Локация сущности"
            value={locId || world.locations[0]?.id || ""}
            onChange={(e) => setLocId(e.target.value)}
            className="field px-2.5 py-1.5 text-xs"
          >
            {world.locations.map((l) => (
              <option key={l.id} value={l.id}>
                Локация: {l.title}
              </option>
            ))}
          </select>
        )}
        {tab === "npcs" && (
          <input
            type="text"
            value={role}
            onChange={(e) => setRole(e.target.value)}
            placeholder="Роль (например, Смотритель)"
            aria-label="Роль NPC"
            className="field px-2.5 py-1.5 text-xs"
          />
        )}
        {tab === "passages" && (
          <>
            <select
              aria-label="Откуда проход"
              value={fromLoc || world.locations[0]?.id || ""}
              onChange={(e) => setFromLoc(e.target.value)}
              className="field px-2.5 py-1.5 text-xs"
            >
              {world.locations.map((l) => (
                <option key={l.id} value={l.id}>
                  Из: {l.title}
                </option>
              ))}
            </select>
            <select
              aria-label="Куда проход"
              value={toLoc || world.locations[0]?.id || ""}
              onChange={(e) => setToLoc(e.target.value)}
              className="field px-2.5 py-1.5 text-xs"
            >
              {world.locations.map((l) => (
                <option key={l.id} value={l.id}>
                  В: {l.title}
                </option>
              ))}
            </select>
          </>
        )}
        <button type="submit" disabled={!title.trim()} className="btn btn-primary px-3 py-1.5 text-xs">
          + Добавить в справочник
        </button>
      </form>
    </div>
  );
}
