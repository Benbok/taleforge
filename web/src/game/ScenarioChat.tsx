import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import BackButton from "../components/BackButton";
import ConnectionBanner from "../components/ConnectionBanner";
import Header from "../components/Header";
import { useGame } from "../stores/game";
import CabinetLink from "./CabinetLink";
import ChatFeed from "./ChatFeed";
import ProposalDictation from "./ProposalDictation";
import ScenarioDiceCard from "./ScenarioDiceCard";
import ScenarioJournal from "./ScenarioJournal";
import ScenarioParty from "./ScenarioParty";
import ScenarioQuestProgress from "./ScenarioQuestProgress";
import SceneSlides from "./SceneSlides";
import SessionControls from "./SessionControls";

const PHASE_LABELS: Record<string, string> = {
  idle: "Ожидание старта",
  presenting: "Просмотр сцены",
  collecting: "Сбор заявок",
  voting: "Голосование",
  deciding: "Решение мастера",
  awaiting_roll: "Ожидание броска",
  resolving: "Подведение итога",
  completed: "Ход завершён",
};

const DEADLINE_LABELS: Record<string, string> = {
  collecting: "До конца сбора заявок",
  voting: "До конца голосования",
  awaiting_roll: "До автоброска",
};

const TRAIT_LABELS: Record<string, string> = {
  str: "Сила",
  dex: "Ловкость",
  con: "Телосложение",
  int: "Интеллект",
  wis: "Мудрость",
  cha: "Харизма",
};

function useCountdown(deadlineAt: string | null | undefined, offsetMs: number): number | null {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!deadlineAt) return;
    setNowMs(Date.now());
    const id = setInterval(() => setNowMs(Date.now()), 500);
    return () => clearInterval(id);
  }, [deadlineAt]);

  if (!deadlineAt) return null;
  const target = Date.parse(deadlineAt);
  if (!Number.isFinite(target)) return null;
  return Math.max(0, Math.ceil((target - (nowMs + offsetMs)) / 1000));
}

function ScenarioPhaseBar({ phase, intro, secondsLeft }: { phase: string; intro: boolean; secondsLeft: number | null }) {
  const title = intro && phase === "collecting" ? "Знакомство и название"
    : intro && phase === "voting" ? "Выбор названия" : (PHASE_LABELS[phase] ?? phase);
  const deadlineLabel = DEADLINE_LABELS[phase];
  const remaining = deadlineLabel ? secondsLeft : null;
  return (
    <div className="sticky top-0 z-30 border-b border-line bg-bg px-3 py-1.5 sm:px-5 lg:static">
      <section aria-label="Текущая фаза хода" className="flex min-h-12 items-center justify-between gap-2 rounded-lg border border-line bg-surface px-3 py-1.5">
        <div className="min-w-0">
          <p className="font-mono text-[11px] font-semibold uppercase tracking-wider text-patina">{title}</p>
          {remaining !== null && <p className="text-xs text-muted">
            {remaining === 0 ? "Время вышло" : deadlineLabel}
          </p>}
        </div>
        {remaining !== null && remaining > 0 && (
          <div className="flex shrink-0 items-center gap-2.5">
            <span role="timer" aria-label={deadlineLabel} className={`font-mono text-2xl leading-none font-semibold tabular-nums ${
              remaining <= 10 ? "text-warn" : "text-ink"
            }`}>
              {`${String(Math.floor(remaining / 60)).padStart(2, "0")}:${String(remaining % 60).padStart(2, "0")}`}
            </span>
            <span className="grid h-8 w-7 place-items-center border-x border-accent/30 text-accent" aria-hidden="true">
              <svg viewBox="0 0 20 28" className="h-6 w-4" fill="none">
                <path d="M3 3h14M3 25h14M5 3v5c0 2 2 4 5 6-3 2-5 4-5 6v5m10-22v5c0 2-2 4-5 6 3 2 5 4 5 6v5" stroke="currentColor" />
                <path d="m6 23 4-4 4 4z" fill="currentColor" />
              </svg>
            </span>
          </div>
        )}
      </section>
    </div>
  );
}

export default function ScenarioChat({
  campaignId,
  canManage = false,
}: {
  campaignId: string;
  canManage?: boolean;
}) {
  const snapshot = useGame((s) => s.snapshot);
  const scenario = useGame((s) => s.scenario);
  const offsetMs = useGame((s) => s.scenarioClockOffsetMs);
  const socket = useGame((s) => s.socket);
  const heroes = useGame((s) => s.heroes);
  const messages = useGame((s) => s.messages);

  const [draftText, setDraftText] = useState("");
  const [stageFullscreen, setStageFullscreen] = useState(false);
  const [viewMode, setViewMode] = useState<"stage" | "history" | "journal">("stage");
  const lastRoundRef = useRef<number>(0);

  const serverDraft = scenario?.my_entry?.draft_text ?? "";
  const roundNumber = scenario?.round_number ?? 0;

  useEffect(() => {
    if (roundNumber !== lastRoundRef.current) {
      lastRoundRef.current = roundNumber;
      setDraftText(serverDraft);
    }
  }, [roundNumber, serverDraft]);

  const secondsLeft = useCountdown(scenario?.deadline_at, offsetMs);
  const heroList = useMemo(() => Object.values(heroes), [heroes]);
  const myHero = useMemo(
    () => heroList.find((h) => h.seat_id && h.seat_id === snapshot?.me.seat_id) ?? null,
    [heroList, snapshot?.me.seat_id],
  );

  function sendDraft(nextText: string) {
    if (!scenario || !socket) return;
    socket.send("scenario.draft.save", { round_number: scenario.round_number, text: nextText });
  }

  function handleDraftChange(nextText: string) {
    setDraftText(nextText);
    sendDraft(nextText);
  }

  function handleSubmitProposal(e: React.FormEvent) {
    e.preventDefault();
    if (scenario?.phase !== "collecting" || !socket) return;
    const trimmed = draftText.trim();
    if (!trimmed) return;
    socket.send("scenario.proposal.submit", { round_number: scenario.round_number, text: trimmed });
  }

  function handleVote(cardId: string) {
    if (!scenario || !socket) return;
    socket.send("scenario.vote.cast", { round_number: scenario.round_number, card_id: cardId });
  }

  function handleRoll() {
    if (!scenario || !socket) return;
    socket.send("scenario.roll.request", { round_number: scenario.round_number });
  }

  function fillMoveProposal(title: string) {
    const text = `Перейти в «${title}»`;
    setDraftText(text);
    sendDraft(text);
  }

  const isLegacy = scenario === null;
  const isLobby = scenario?.status === "lobby";
  const isActive = scenario?.status === "active";
  const isFinished = scenario?.status === "finished";
  const isIntro = scenario?.round_kind === "intro";
  const sceneId = scenario?.scene_message_id;
  const displayTurn = scenario ? (scenario.turn_number ?? scenario.turns_played) : 0;
  const phase = scenario?.phase;
  const presenting = phase === "presenting";
  const currentSceneMessage = useMemo(() => {
    if (isLegacy) return null;
    if (phase === "awaiting_roll" || phase === "resolving") {
      for (let i = messages.length - 1; i >= 0; i--) {
        const message = messages[i];
        if (message.data?.round_number === roundNumber &&
            message.data.journal?.some((block) => block.role === "master" && block.action === "roll")) return message;
      }
    }
    if (sceneId) {
      const exact = messages.find((m) => m.id === sceneId);
      if (exact) return exact;
    }
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].kind === "narration" || (messages[i].data?.slides ?? messages[i].data?.journal)?.length) {
        return messages[i];
      }
    }
    return null;
  }, [isLegacy, messages, phase, roundNumber, sceneId]);
  const promptAction = phase === "awaiting_roll" ? "roll"
    : phase === "collecting" || presenting ? (isIntro ? "name" : "propose") : null;
  const activePromptEntry = useMemo(() => {
    if (!isActive || !promptAction) return undefined;
    for (let index = messages.length - 1; index >= 0; index--) {
      const data = messages[index].data;
      if (promptAction === "roll" && data?.round_number !== roundNumber) continue;
      const prompt = data?.journal?.find((block) => block.role === "master" && block.action === promptAction);
      if (prompt) return { messageId: messages[index].id, block: prompt };
    }
    return undefined;
  }, [isActive, messages, promptAction, roundNumber]);
  const activePrompt = activePromptEntry?.block;
  const stageShowsMasterPrompt = Boolean(
    viewMode === "stage" &&
      currentSceneMessage &&
      activePrompt &&
      (scenario?.phase === "collecting" || presenting || scenario?.phase === "awaiting_roll") &&
      ((currentSceneMessage.data?.slides ?? currentSceneMessage.data?.journal)?.some(
        (b) => b.role === "master" && b.action === promptAction,
      )),
  );
  const panelPrompt = stageShowsMasterPrompt
    ? null
    : activePrompt?.text ??
      (scenario?.phase === "voting"
        ? isIntro
          ? "Выберите название отряда."
          : "Какую заявку выбирает отряд?"
        : promptAction === "name"
          ? "Предложите название отряда."
          : promptAction === "propose"
            ? "Что делает отряд?"
            : null);
  const questProgress = scenario?.quest_progress;
  const questClues = new Set(questProgress?.tasks.flatMap((task) =>
    task.evidence.filter((entry) => entry.kind === "clue").map((entry) => entry.id),
  ));
  const otherClues = scenario?.revealed_clues.filter((clue) => !questClues.has(clue.id)) ?? [];

  return (
    <div
      className={`flex flex-col bg-bg ${
        stageFullscreen ? "h-dvh overflow-hidden" : "min-h-dvh lg:h-dvh lg:overflow-hidden"
      }`}
    >
      <div className={stageFullscreen ? "hidden" : undefined}>
        <Header><BackButton fallback="/" /></Header>
      </div>
      <div
        className={`flex-wrap items-center justify-between gap-3 border-b border-line bg-surface px-4 py-3 ${
          stageFullscreen ? "hidden" : "flex"
        }`}
      >
        <div>
          <p className="text-xs text-patina">
            {isLegacy
              ? "Архивная партия · только чтение"
              : scenario?.party_name
                ? `Групповое приключение · команда «${scenario.party_name}»`
                : "Групповое приключение"}
          </p>
          <h1 className="font-heading text-xl text-ink">{snapshot?.campaign.name ?? "Партия"}</h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {scenario && (
            <span className="rounded-full border border-line bg-raised px-3 py-1 font-mono text-xs text-ink-2">
              {isIntro ? "Вступление · Ход 0" : `Ход ${displayTurn}`}
            </span>
          )}
          <CabinetLink campaignId={campaignId} canManage={canManage} />
          <ScenarioParty key={campaignId} campaignId={campaignId} name={scenario?.party_name} />
          {!isLegacy && (
            <div className="inline-flex rounded-xl border border-line bg-raised p-0.5 text-xs" role="group" aria-label="Режим просмотра">
              <button
                type="button"
                className={`rounded-lg px-2.5 py-1 transition ${viewMode === "stage" ? "bg-surface font-semibold text-ink shadow-xs" : "text-muted hover:text-ink"}`}
                onClick={() => setViewMode("stage")}
              >
                Сцена
              </button>
              <button
                type="button"
                className={`rounded-lg px-2.5 py-1 transition ${viewMode === "history" ? "bg-surface font-semibold text-ink shadow-xs" : "text-muted hover:text-ink"}`}
                onClick={() => setViewMode("history")}
              >
                История
              </button>
              <button
                type="button"
                className={`rounded-lg px-2.5 py-1 transition ${viewMode === "journal" ? "bg-surface font-semibold text-ink shadow-xs" : "text-muted hover:text-ink"}`}
                onClick={() => setViewMode("journal")}
              >
                Журнал
              </button>
            </div>
          )}
          {!isLegacy && <SessionControls campaignId={campaignId} compact />}
        </div>
      </div>
      <ConnectionBanner />
      {scenario && isActive && <ScenarioPhaseBar phase={scenario.phase} intro={isIntro} secondsLeft={secondsLeft} />}

      <div
        className={`grid min-h-0 min-w-0 flex-1 grid-cols-1 ${
          stageFullscreen
            ? "grid-rows-[minmax(0,1fr)_auto] gap-2 p-2 sm:gap-3 sm:p-4"
            : "gap-3 p-3 lg:grid-cols-[20rem_minmax(0,1fr)] lg:grid-rows-[minmax(0,1fr)_auto] lg:gap-5 lg:p-5"
        }`}
      >
        <aside
          id="scenario-scene-info"
          className={`row-start-3 min-w-0 flex-col gap-3 lg:col-start-1 lg:row-start-1 lg:row-span-2 lg:min-h-0 lg:overflow-y-auto ${
            stageFullscreen ? "hidden" : "flex"
          }`}
          aria-label="Сведения сцены"
        >
          {questProgress && <ScenarioQuestProgress progress={questProgress} />}

          {scenario?.situation && (
            <section className="card space-y-1.5 p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-mono text-[11px] uppercase tracking-wider text-patina">Ситуация</p>
                {scenario.branch_title && (
                  <span className="rounded-full border border-line bg-raised px-2 py-0.5 text-[11px] text-muted">
                    {scenario.branch_title}
                  </span>
                )}
              </div>
              <h2 className="font-heading text-base font-bold text-ink">{scenario.situation.title}</h2>
              <p className="text-xs leading-relaxed text-ink-2">{scenario.situation.description}</p>
              {scenario.objective && (
                <p className="text-xs font-medium text-accent">Задача: {scenario.objective}</p>
              )}
            </section>
          )}

          {scenario?.location && (
            <section className="card space-y-2 p-3.5">
              <p className="font-mono text-[11px] uppercase tracking-wider text-patina">Локация</p>
              <h2 className="font-heading text-base font-bold text-ink">{scenario.location.title}</h2>
              <p className="text-xs leading-relaxed text-ink-2">{scenario.location.description}</p>
              {scenario.location.features && scenario.location.features.length > 0 && (
                <ul className="space-y-0.5 text-xs text-muted">
                  {scenario.location.features.map((feat, i) => (
                    <li key={i}>• {feat}</li>
                  ))}
                </ul>
              )}
              {scenario.passages.length > 0 && (
                <div className="space-y-1 pt-1">
                  <p className="text-[11px] font-semibold text-muted">Проходы:</p>
                  <div className="flex flex-wrap gap-1.5">
                    {scenario.passages.map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        disabled={!p.open || !isActive || isIntro || scenario.phase !== "collecting" || !scenario.is_participant}
                        onClick={() => fillMoveProposal(String(p.to_location_title ?? p.title))}
                        className="btn px-2 py-1 text-xs disabled:opacity-50"
                        title={p.open ? `Перейти: ${p.to_location_title}` : "Проход закрыт"}
                      >
                        {p.title} ({p.open ? p.to_location_title : "закрыто"})
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </section>
          )}

          {scenario && scenario.npcs.length > 0 && (
            <section className="card space-y-1.5 p-3.5">
              <p className="font-mono text-[11px] uppercase tracking-wider text-patina">Персонажи рядом</p>
              <ul className="space-y-2 text-xs text-ink-2">
                {scenario.npcs.map((n) => (
                  <li key={n.id}>
                    <p className="font-semibold text-ink">
                      {n.title}
                      {n.role ? <span className="font-normal text-muted"> — {n.role}</span> : null}
                    </p>
                    {n.description && <p className="mt-0.5 leading-snug text-muted">{n.description}</p>}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {otherClues.length > 0 && (
            <section className="card space-y-1.5 p-3.5">
              <p className="font-mono text-[11px] uppercase tracking-wider text-patina">
                {questProgress ? "Другие улики" : "Раскрытые улики"}
              </p>
              <ul className="space-y-1 text-xs text-ink-2">
                {otherClues.map((c) => (
                  <li key={c.id}>
                    <span className="font-semibold text-ink">{c.title}:</span> {c.description}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {scenario && scenario.public_facts.length > 0 && (
            <section className="card space-y-1.5 p-3.5">
              <p className="font-mono text-[11px] uppercase tracking-wider text-patina">Известные факты</p>
              <ul className="space-y-1 text-xs text-ink-2">
                {scenario.public_facts.map((f) => (
                  <li key={f.id}>
                    <span className="font-semibold text-ink">{f.title}:</span> {f.description}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {scenario && Object.keys(scenario.inventories).length > 0 && (
            <section className="card space-y-1.5 p-3.5">
              <p className="font-mono text-[11px] uppercase tracking-wider text-patina">Инвентари</p>
              <ul className="space-y-1 text-xs text-ink-2">
                {Object.entries(scenario.inventories).map(([chId, items]) => {
                  const hero = heroList.find((h) => h.id === chId);
                  return (
                    <li key={chId}>
                      <span className="font-semibold text-ink">{hero?.name ?? chId}:</span>{" "}
                      {items.length ? items.map((it) => it.title).join(", ") : "пусто"}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          {snapshot?.me.role === "player" && !myHero && !isLegacy && (
            <section className="card space-y-2 p-3.5">
              <p className="text-xs text-muted">Для участия выберите или создайте героя.</p>
              <Link className="btn btn-primary px-3 py-1.5 text-xs" to={`/c/${campaignId}/hero`}>
                Выбрать или создать героя
              </Link>
            </section>
          )}
        </aside>

        <main
          className={`row-start-1 flex min-w-0 flex-col gap-3 ${
            stageFullscreen ? "min-h-0" : "min-h-[48dvh] lg:col-start-2 lg:row-start-1 lg:min-h-0"
          }`}
        >
          {viewMode === "journal" && !isLegacy ? (
            <ScenarioJournal campaignId={campaignId} />
          ) : viewMode === "stage" && !isLegacy && currentSceneMessage ? (
            <SceneSlides
              campaignId={campaignId}
              message={currentSceneMessage}
              heroes={heroes}
              fullscreen={stageFullscreen}
              onToggleFullscreen={() => setStageFullscreen((v) => !v)}
            />
          ) : (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line bg-surface">
              <ChatFeed campaignId={campaignId} sceneJournal={!isLegacy} activePrompt={activePrompt} />
            </div>
          )}

          {isLegacy && (
            <div className="card p-3 text-center text-xs text-muted" role="status">
              История старой партии доступна только для чтения.
            </div>
          )}

          {isLobby && (
            <div className="card p-3.5 text-sm text-muted" role="status">
              Партия в лобби. Ведущий запустит сессию, когда состав будет готов.
            </div>
          )}

          {isFinished && scenario && (
            <section className="card border-accent/40 bg-accent/5 p-4" aria-label="Развязка приключения">
              <h2 className="font-heading text-lg font-bold text-ink">
                {scenario.ending_title ?? "Приключение завершено"}
              </h2>
              {scenario.ending_description && (
                <p className="mt-1 text-sm text-ink-2">{scenario.ending_description}</p>
              )}
            </section>
          )}
        </main>
          {isActive && scenario && viewMode !== "journal" && (
            <section
              id="scenario-turn-panel"
              aria-label="Панель хода группы"
              className={`card row-start-2 min-w-0 space-y-4 ${
                stageFullscreen
                  ? "max-h-[40dvh] overflow-y-auto p-3 sm:p-5"
                  : "p-4 sm:p-5 lg:col-start-2 lg:row-start-2 lg:max-h-[36dvh] lg:overflow-y-auto"
              }`}
            >
              {panelPrompt && (
                <div className="border-l-2 border-accent pl-3">
                  <p className="text-xs font-semibold text-accent">Мастер · игрокам</p>
                  <p className="mt-1 whitespace-pre-line break-words text-sm text-ink">{panelPrompt}</p>
                </div>
              )}
              {(scenario.phase === "collecting" || presenting) && (
                <>
                  <p className="text-xs text-muted">
                    {isIntro ? "Название команды" : "Предложения группы"} · {scenario.submitted_count} из {scenario.participants_count}
                  </p>
                  {!scenario.is_participant ? (
                    <p className="text-sm text-muted">Вы присоединитесь со следующего хода.</p>
                  ) : scenario.my_entry?.submitted ? (
                    <div className="rounded-xl border border-line bg-raised p-3 text-sm text-ink-2">
                      <p className="font-semibold text-ink">Заявка отправлена</p>
                      <p className="mt-1">{scenario.my_entry.submitted_text}</p>
                    </div>
                  ) : (
                    <form onSubmit={handleSubmitProposal} className="flex flex-col gap-2">
                      <textarea
                        rows={isIntro ? 2 : 3}
                        value={draftText}
                        onChange={(e) => handleDraftChange(e.target.value)}
                        placeholder={
                          isIntro
                            ? "Предложите название вашей команды (черновик сохраняется автоматически)…"
                            : "Опишите действие группы (черновик сохраняется автоматически)…"
                        }
                        className="input w-full p-2.5 text-sm text-ink"
                      />
                      <div className="flex flex-wrap items-start gap-2">
                        <ProposalDictation
                          key={`${campaignId}:${scenario.session_id}:${roundNumber}`}
                          campaignId={campaignId}
                          onTranscript={(text) => handleDraftChange([draftText.trimEnd(), text].filter(Boolean).join(" "))}
                        />
                        {presenting && !scenario.scene_ready && (
                          <button
                            type="button"
                            onClick={() => socket?.send("scenario.scene.ready", { round_number: roundNumber })}
                            className="btn px-3 py-2 text-sm"
                          >
                            К заявкам
                          </button>
                        )}
                        <button
                          type="submit"
                          disabled={presenting || !draftText.trim()}
                          className="btn btn-primary ml-auto px-4 py-2 text-sm disabled:opacity-50"
                        >
                          {isIntro ? "Предложить название" : "Отправить"}
                        </button>
                      </div>
                    </form>
                  )}
                  {presenting && <p className="text-xs text-muted" role="status">
                    Сцену просмотрели {scenario.scene_ready_count ?? 0} из {scenario.participants_count}. Можно подготовить черновик.
                  </p>}
                </>
              )}

              {scenario.phase === "voting" && (
                <>
                  <p className="text-xs text-muted">Проголосовали {scenario.voted_count} из {scenario.participants_count}</p>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {scenario.cards.map((card) => {
                      const chosen = scenario.my_entry?.vote_card_id === card.card_id;
                      return (
                        <article
                          key={card.card_id}
                          className={`flex flex-col justify-between gap-2 rounded-xl border p-3 ${
                            chosen ? "border-accent bg-accent/10" : "border-line bg-raised"
                          }`}
                        >
                          <div>
                            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                              <p className="text-xs font-semibold text-patina">
                                {card.character_name || card.user_name || "Игрок"}
                              </p>
                              {card.votes != null && (
                                <span className={`rounded-full border px-2 py-0.5 text-xs tabular-nums ${
                                  card.votes > 0 ? "border-accent/40 bg-accent/10 font-semibold text-ink" : "border-line text-muted"
                                }`}>
                                  Голосов: {card.votes}
                                </span>
                              )}
                            </div>
                            <p className="mt-1 text-sm text-ink">{card.text}</p>
                          </div>
                          {scenario.is_participant && (
                            <button
                              type="button"
                              disabled={Boolean(scenario.my_entry?.voted)}
                              onClick={() => handleVote(card.card_id)}
                              className="btn self-end px-3 py-1 text-xs disabled:opacity-50"
                            >
                              {chosen ? "Выбрано" : "Голосовать"}
                            </button>
                          )}
                        </article>
                      );
                    })}
                  </div>
                </>
              )}

              {scenario.phase === "deciding" && (
                <div className="space-y-1 text-sm text-ink-2">
                  <p className="font-semibold text-ink">
                    {isIntro ? "Мастер знакомит команду со сценой…" : "Мастер оценивает выбранную заявку…"}
                  </p>
                  {scenario.cards.find((c) => c.card_id === scenario.selected_card_id) && (
                    <p className="text-xs text-muted">
                      «{scenario.cards.find((c) => c.card_id === scenario.selected_card_id)?.text}»
                    </p>
                  )}
                </div>
              )}

              {scenario.phase === "awaiting_roll" && (
                <div className="space-y-2">
                  <ScenarioDiceCard difficulty={scenario.decision?.difficulty} actor={scenario.decision?.actor_name} />
                  {scenario.decision && (
                    <div className="rounded-xl border border-line bg-raised p-3 text-sm">
                      <p className="font-semibold text-ink">{scenario.decision.action_summary}</p>
                      {scenario.decision.narration && !activePrompt && (
                        <p className="mt-1 text-xs text-ink-2">{scenario.decision.narration}</p>
                      )}
                      <p className="mt-1 text-xs text-patina">
                        {TRAIT_LABELS[scenario.decision.trait ?? ""] ?? scenario.decision.trait}
                      </p>
                      {scenario.decision.risk && (
                        <p className="mt-1 text-xs text-warn">Риск: {scenario.decision.risk}</p>
                      )}
                    </div>
                  )}
                  {scenario.can_roll ? (
                    <button type="button" onClick={handleRoll} className="btn btn-primary px-4 py-2 text-sm">
                      Бросить кубик (d20)
                    </button>
                  ) : (
                    <p className="text-sm text-muted" role="status">
                      Ожидаем бросок автора победившей заявки…
                    </p>
                  )}
                </div>
              )}

              {scenario.phase === "resolving" && (
                <div className="space-y-1.5 text-sm text-ink-2">
                  <p className="font-semibold text-ink">Мастер подводит итог…</p>
                  {scenario.roll_result && <ScenarioDiceCard roll={scenario.roll_result} />}
                </div>
              )}
            </section>
          )}
      </div>
    </div>
  );
}
