import { useState } from "react";
import type { AdventureDocumentV1, Approach, Condition, Effect } from "./adventureDocument";

const card = "rounded-xl border border-line bg-raised p-4";

export default function AdventureGraph({ document }: { document: AdventureDocumentV1 }) {
  const { world, adventure } = document;
  const [selected, select] = useState("");
  const [selectedApproach, selectApproach] = useState("");
  const nodes = new Map([...adventure.situations, ...adventure.endings].map((node) => [node.id, node]));
  const nodeId = nodes.has(selected) ? selected : adventure.initial_state.situation_id;
  const node = nodes.get(nodeId)!;
  const details = adventure.situations.find(({ id }) => id === nodeId);
  const mainQuest = adventure.quests.find(({ id }) => id === adventure.main_quest_id)!;
  const limitEnding = adventure.endings.find(({ kind }) => kind === "limit")!;
  const locationTitles = new Map(world.locations.map(({ id, title }) => [id, title]));
  const npcTitles = new Map(world.npcs.map(({ id, title }) => [id, title]));
  const clueTitles = new Map(adventure.clues.map(({ id, title }) => [id, title]));
  const passageTitles = new Map(world.passages.map(({ id, title }) => [id, title]));
  const itemTitles = new Map(world.items.map(({ id, title }) => [id, title]));
  const objectTitles = new Map(world.objects.map(({ id, title }) => [id, title]));

  function describeCondition({ mode, predicates }: Condition) {
    if (!predicates.length) return "Без условий";
    const parts = predicates.map(({ kind, target_id: id, at_least }) => {
      switch (kind) {
        case "clue_revealed": return `Раскрыта улика «${clueTitles.get(id)}»`;
        case "passage_open": return `Открыт проход «${passageTitles.get(id)}»`;
        case "party_has_item": return `У группы есть «${itemTitles.get(id)}»`;
        case "npc_attitude_at_least": return `Отношение «${npcTitles.get(id)}» не ниже ${at_least}`;
      }
    });
    return parts.join(mode === "all" ? " и " : " или ");
  }

  function describeEffect({ kind, target_id: id, min_delta, max_delta }: Effect) {
    switch (kind) {
      case "reveal_clue": return `Раскрыть улику «${clueTitles.get(id)}»`;
      case "open_passage": return `Открыть проход «${passageTitles.get(id)}»`;
      case "give_item": return `Передать группе «${itemTitles.get(id)}»`;
      case "change_npc_attitude": return `Изменить отношение «${npcTitles.get(id)}» на величину от ${min_delta} до ${max_delta}`;
    }
  }

  function approachDetails(approach: Approach) {
    const check = approach.check;
    return <>
      <p className="text-ink-2">{approach.description}</p>
      <dl className="mt-2 grid gap-2 text-sm">
        <div><dt className="font-medium text-ink">Место</dt><dd>{approach.location_ids.map((id) => locationTitles.get(id)).join(", ")}</dd></div>
        <div><dt className="font-medium text-ink">Доступность</dt><dd>{describeCondition(approach.requires)}</dd></div>
        <div><dt className="font-medium text-ink">Проверка</dt><dd>{check ? `${check.trait}, сложность ${check.min_difficulty}–${check.max_difficulty}` : "Без броска"}</dd></div>
        <div><dt className="font-medium text-ink">Допустимые последствия успеха</dt><dd>{approach.on_success.map(describeEffect).join(" · ") || "Без изменений"}</dd></div>
        {check && <div><dt className="font-medium text-ink">Допустимые последствия провала</dt><dd>{approach.on_failure.map(describeEffect).join(" · ") || "Без изменений"}</dd></div>}
      </dl>
    </>;
  }

  return <section className="grid gap-6" aria-labelledby="adventure-preview-heading">
    <header className="rounded-2xl border border-line bg-surface p-5">
      <p className="text-sm text-muted">{world.title} · Авторский предпросмотр</p>
      <h2 id="adventure-preview-heading" className="font-heading text-2xl font-semibold text-ink">{adventure.title}</h2>
      <p className="mt-2 text-sm text-ink-2">{adventure.premise}</p>
      <nav aria-label="Разделы приключения" className="mt-4 flex flex-wrap gap-x-4 gap-y-2 text-sm">
        <a href="#adventure-routes-heading" className="text-accent underline">Квесты и пути к цели</a>
        <a href="#adventure-graph-heading" className="text-accent underline">Сюжетный граф</a>
      </nav>
    </header>

    <section className="grid gap-3" aria-labelledby="adventure-routes-heading">
      <h3 id="adventure-routes-heading" className="scroll-mt-24 font-heading text-xl text-ink">Квесты и пути к цели</h3>
      {adventure.quests.map((quest) => <section key={quest.id} className="grid gap-4 rounded-2xl border border-line bg-surface p-4 sm:p-5">
        <header>
          {quest.id === mainQuest.id && <p className="text-xs text-muted">Основной квест</p>}
          <h4 className="font-heading text-lg text-ink">{quest.title}</h4>
          <p className="text-sm text-ink-2">{quest.description}</p>
        </header>
        {quest.task_ids.map((id) => {
          const task = adventure.tasks.find((value) => value.id === id)!;
          return <section key={id} className="grid gap-3 border-t border-line pt-3">
            <header>
              <h5 className="font-medium text-ink">{task.title}</h5>
              <p className="text-sm text-ink-2">{task.description} {task.stakes}</p>
              <p className="mt-1 text-sm text-accent">Условие выполнения · {describeCondition(task.completion)}</p>
            </header>
            <div className="grid gap-3 md:grid-cols-3">
              {task.routes.map((route) => <section key={route.id} className={card}>
                <h6 className="font-heading text-base text-ink">{route.title}</h6>
                <p className="mt-1 text-sm text-muted">{route.description}</p>
                <ol className="mt-3 grid gap-2">
                  {route.steps.map((step, i) => {
                    const situation = adventure.situations.find(({ id }) => id === step.situation_id)!;
                    const approach = situation.approaches.find(({ id }) => id === step.approach_id)!;
                    return <li key={i} className="border-l-2 border-accent/40 pl-3 text-sm">
                      <a href="#adventure-node-heading" onClick={() => {
                        select(situation.id);
                        selectApproach(approach.id);
                      }} className="text-left text-accent underline">
                        {approach.title}
                      </a>
                      <p className="text-muted">{approach.location_ids.map((id) => locationTitles.get(id)).join(", ")}</p>
                      <p className="text-muted">{describeCondition(approach.requires)}</p>
                    </li>;
                  })}
                </ol>
              </section>)}
            </div>
          </section>;
        })}
      </section>)}
    </section>

    <section className="grid gap-3" aria-labelledby="adventure-graph-heading">
      <h3 id="adventure-graph-heading" className="scroll-mt-24 font-heading text-xl text-ink">Сюжетный граф</h3>
      <div className="grid items-start gap-4 md:grid-cols-2">
        <ul className="grid gap-3" aria-label="Узлы и переходы">
          {adventure.situations.map((situation) => <li key={situation.id} className={card}>
            {situation.id === adventure.initial_state.situation_id && <p className="text-xs text-muted">Старт · {locationTitles.get(adventure.initial_state.location_id)}</p>}
            <button type="button" aria-pressed={nodeId === situation.id} onClick={() => select(situation.id)} className="text-left font-semibold text-accent underline">
              {situation.title}
            </button>
            <ol className="mt-3 grid gap-2">
              {adventure.transitions.filter(({ from }) => from === situation.id).map(({ id, to, when }) => <li key={id} className="border-l-2 border-accent/40 pl-3 text-sm">
                <p className="text-muted">{describeCondition(when)}</p>
                <button type="button" onClick={() => select(to)} className="text-left text-accent underline">
                  <span aria-hidden="true">→ </span>{nodes.get(to)?.title}
                </button>
              </li>)}
            </ol>
          </li>)}
          {adventure.endings.map((ending) => <li key={ending.id} className={card}>
            <p className="text-xs text-muted">{ending.id === limitEnding.id ? "Финал по лимиту" : "Финал"}</p>
            <button type="button" aria-pressed={nodeId === ending.id} onClick={() => select(ending.id)} className="text-left font-semibold text-accent underline">
              {ending.title}
            </button>
          </li>)}
        </ul>
        <section className={card} aria-labelledby="adventure-node-heading" aria-live="polite">
          <h4 id="adventure-node-heading" className="scroll-mt-24 font-heading text-lg text-ink">{node.title}</h4>
          <p className="mt-1 text-sm text-ink-2">{node.description}</p>
          {node.author_notes && <p className="mt-2 text-sm text-muted">Заметки автора · {node.author_notes}</p>}
          {details && <div className="mt-4 grid gap-3 text-sm text-ink-2">
            <dl className="grid gap-2">
              <div><dt className="font-medium text-ink">Локации</dt><dd>{details.location_ids.map((id) => locationTitles.get(id)).join(", ")}</dd></div>
              {!!details.npc_ids.length && <div><dt className="font-medium text-ink">Участники</dt><dd>{details.npc_ids.map((id) => npcTitles.get(id)).join(", ")}</dd></div>}
              {!!details.object_ids.length && <div><dt className="font-medium text-ink">Объекты</dt><dd>{details.object_ids.map((id) => objectTitles.get(id)).join(", ")}</dd></div>}
              {!!details.clue_ids.length && <div><dt className="font-medium text-ink">Улики</dt><dd>
                <ul className="space-y-1">{details.clue_ids.map((id) => {
                  const clue = adventure.clues.find((entry) => entry.id === id)!;
                  return <li key={id}>{clue.title} · {clue.sources.map((source) => {
                    const situation = adventure.situations.find((entry) => entry.id === source.situation_id);
                    return situation?.approaches.find((entry) => entry.id === source.approach_id)?.title;
                  }).join(", ")}</li>;
                })}</ul>
              </dd></div>}
            </dl>
            {details.approaches.map((approach) => <details key={approach.id} open={selectedApproach === approach.id || undefined} className="rounded-lg border border-line p-3">
              <summary className="cursor-pointer font-medium text-ink">{approach.title}</summary>
              <div className="mt-2">{approachDetails(approach)}</div>
            </details>)}
          </div>}
        </section>
      </div>
    </section>
  </section>;
}
