import { useEffect, useRef, useState } from "react";
import type { VoiceData } from "../lib/types";
import { useGame } from "../stores/game";
import { sound } from "./sound";
import { claimAutoplay, clock, voiceUrl } from "./voice";

/** Кто сейчас звучит; остальные автозапуски ждут своей очереди, чтобы голоса не перебивали друг друга. */
let speaking: { stop: () => void } | null = null;
const queue: (() => void)[] = [];
const WAIT_PART_MS = 90_000; // следующая часть озвучки не пришла за это время — отпускаем очередь

/** Ручной запуск перебивает того, кто звучит; очередь автозапусков при этом не трогается. */
function takeOver(who: { stop: () => void }) {
  const prev = speaking;
  speaking = who;
  if (prev && prev !== who) prev.stop();
}

function release(who: { stop: () => void }) {
  if (speaking !== who) return;
  speaking = null;
  queue.shift()?.();
}

/** Плеер голосовой реплики: живой голос автора или мастера. Длинное повествование озвучено частями (clips):
 * они играют подряд одной дорожкой; expected — сколько частей ждать, если не все ещё готовы. */
export default function VoiceClip({
  clips,
  expected,
  autoPlay,
  replayOnMount = false,
  onPlaybackStart,
  compactOnMobile = false,
  caption = "Озвучка мастера",
}: {
  clips: VoiceData[];
  expected?: number;
  autoPlay?: boolean;
  /** Переход к слайду — ручное действие, запись можно запустить повторно. */
  replayOnMount?: boolean;
  onPlaybackStart?: () => void;
  compactOnMobile?: boolean;
  /** Подпись плеера: озвучка мастера или голосовое самого игрока. */
  caption?: string;
}) {
  const campaignId = useGame((s) => s.snapshot?.campaign.id);
  const audios = useRef(new Map<string, HTMLAudioElement>());
  const [state, setState] = useState<"idle" | "loading" | "playing" | "waiting">("idle");
  const [error, setError] = useState<string | null>(null);
  const [part, setPart] = useState(0);
  const [pos, setPos] = useState(0);
  const total = Math.max(expected ?? 0, clips.length);
  const latest = useRef({ clips, total });
  latest.current = { clips, total };
  const me = useRef({ stop: () => stop() });
  const waitTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const waitingFor = useRef(0);

  const ducking = useRef(false);
  // пока звучит голос мастера или игрока, музыка сцены тише
  const duck = (on: boolean) => {
    if (ducking.current === on) return;
    ducking.current = on;
    sound.duck(on);
  };
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      for (const a of audios.current.values()) a.pause();
      if (waitTimer.current) clearTimeout(waitTimer.current);
      if (ducking.current) sound.duck(false);
      release(me.current);
    };
  }, []);

  function stop() {
    audios.current.forEach((a) => a.pause());
    if (waitTimer.current) clearTimeout(waitTimer.current);
    setState("idle");
    duck(false);
    release(me.current);
  }

  function finish() {
    setState("idle");
    setPart(0);
    setPos(0);
    duck(false);
    release(me.current);
  }

  // Загрузка записи одна на всех: два запроса подряд (автозапуск и клик) получают один и тот же Audio,
  // иначе второй вытеснил бы первый из реестра, и «Пауза» не остановила бы звучащий.
  const loading = useRef(new Map<string, Promise<HTMLAudioElement>>());
  function audioFor(clip: VoiceData): Promise<HTMLAudioElement> {
    const ready = audios.current.get(clip.id);
    if (ready) return Promise.resolve(ready);
    let load = loading.current.get(clip.id);
    if (!load) {
      load = voiceUrl(campaignId!, clip.id).then((url) => {
        const a = new Audio(url);
        a.ontimeupdate = () => setPos(a.currentTime);
        audios.current.set(clip.id, a);
        loading.current.delete(clip.id);
        return a;
      });
      loading.current.set(clip.id, load);
    }
    return load;
  }

  /** Играет часть i; конец части запускает следующую или ждёт, пока она озвучится. */
  async function playPart(i: number, isCurrent = () => true) {
    const { clips: list, total: want } = latest.current;
    if (i >= list.length) {
      if (i < want) {
        waitingFor.current = i;
        setState("waiting"); // музыка остаётся тише: следующая часть вот-вот прозвучит
        if (waitTimer.current) clearTimeout(waitTimer.current);
        waitTimer.current = setTimeout(finish, WAIT_PART_MS);
      } else finish();
      return;
    }
    setError(null);
    setPart(i);
    try {
      if (!audios.current.has(list[i].id)) setState("loading");
      const a = await audioFor(list[i]);
      if (!alive.current || !isCurrent()) return; // за время загрузки могли перейти к другому слайду
      a.onended = () => {
        setPos(0);
        void playPart(i + 1);
      };
      a.onpause = () => {
        if (!a.ended) setState((s) => (s === "playing" ? "idle" : s));
      };
      a.onplay = () => {
        setState("playing");
        duck(true);
        onPlaybackStart?.();
      };
      takeOver(me.current);
      await a.play();
    } catch (e) {
      setState("idle");
      release(me.current);
      if (e instanceof Error && e.name === "NotAllowedError") return;
      setError(`Не проигрывается: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  // ждали следующую часть — она пришла: играем дальше
  useEffect(() => {
    if (state === "waiting" && clips.length > waitingFor.current) {
      if (waitTimer.current) clearTimeout(waitTimer.current);
      void playPart(waitingFor.current);
    } else if (state === "waiting" && clips.length >= total) finish(); // недостающие части так и не озвучились
  }, [clips.length, total]);

  // свежая реплика играет сама, один раз; если кто-то уже звучит — после него
  const first = clips[0]?.id;
  useEffect(() => {
    if (!autoPlay || !campaignId || !first) return;
    if (replayOnMount) {
      let current = true;
      void playPart(0, () => current);
      return () => { current = false; };
    }
    if (!claimAutoplay(first)) return;
    const start = () => {
      // очередь занимается сразу, а не после загрузки записи: иначе сообщения, пришедшие почти разом,
      // стартуют вместе, и позже загрузившееся перебивает начатое
      speaking = me.current;
      if (alive.current) void playPart(0);
      else release(me.current); // плеер уже убран с экрана: очередь идёт дальше
    };
    if (speaking) queue.push(start);
    else start();
  }, [autoPlay, campaignId, first, replayOnMount]);

  async function toggle() {
    if (state === "loading") return; // запись уже грузится и сама начнёт звучать
    if (state === "playing" || state === "waiting") {
      stop();
      return;
    }
    const cur = clips[part] && audios.current.get(clips[part].id);
    if (cur && cur.currentTime > 0 && !cur.ended) {
      takeOver(me.current);
      try {
        await cur.play();
      } catch (e) {
        setError(`Не проигрывается: ${e instanceof Error ? e.message : String(e)}`);
      }
      return;
    }
    await playPart(part < clips.length ? part : 0);
  }

  const durations = clips.map((c) => c.duration ?? 0);
  const known = durations.reduce((a, b) => a + b, 0);
  const done = durations.slice(0, part).reduce((a, b) => a + b, 0) + pos;
  const pending = clips.length < total;
  const progress = known ? Math.min(1, done / known) : 0;
  const busy = state === "loading" || state === "waiting";
  const label = !clips.length
    ? "Озвучка готовится"
    : state === "playing"
      ? "Пауза"
      : state === "waiting"
        ? "Следующая часть озвучки готовится"
        : "Прослушать голосовое";
  return (
    <div className={`${compactOnMobile ? "flex flex-col sm:my-2 sm:max-w-md sm:rounded-xl sm:border sm:border-line/80 sm:bg-surface/90 sm:p-2.5"
      : "my-2 flex max-w-sm flex-col gap-1 rounded-xl border border-line/80 bg-surface/90 p-2.5 shadow-xs backdrop-blur-xs transition-all sm:max-w-md"}`}>
      <div className="flex items-center gap-3">
        {/* Кнопка воспроизведения / паузы */}
        <button
          type="button"
          onClick={toggle}
          disabled={!clips.length}
          className="relative flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent shadow-xs transition-all hover:brightness-110 active:scale-95 disabled:opacity-50"
          aria-label={label}
          title={label}
        >
          {busy || !clips.length ? (
            <svg className="h-4 w-4 animate-spin text-on-accent" viewBox="0 0 24 24" fill="none">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" />
              <path className="opacity-85" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
          ) : state === "playing" ? (
            <svg className="h-3.5 w-3.5 fill-current" viewBox="0 0 24 24">
              <rect x="6" y="4" width="4" height="16" rx="1" />
              <rect x="14" y="4" width="4" height="16" rx="1" />
            </svg>
          ) : (
            <svg className="ml-0.5 h-3.5 w-3.5 fill-current" viewBox="0 0 24 24">
              <polygon points="5 3 19 12 5 21 5 3" />
            </svg>
          )}
        </button>

        {/* Дорожка и таймкод */}
        <div className={`${compactOnMobile ? "hidden sm:flex" : "flex"} min-w-0 flex-1 flex-col gap-1`}>
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-muted">
              <span className="text-accent">🎙️</span>
              <span>{caption}</span>
              {state === "playing" && (
                <span className="ml-1 inline-flex h-2.5 items-end gap-0.5" aria-hidden="true">
                  <span className="h-2 w-0.5 animate-pulse rounded-full bg-accent" />
                  <span className="h-3 w-0.5 animate-pulse delay-75 rounded-full bg-accent" />
                  <span className="h-1.5 w-0.5 animate-pulse delay-150 rounded-full bg-accent" />
                </span>
              )}
            </span>
            <span className="font-mono text-[11px] tabular-nums text-muted">
              {clock(state === "playing" || done ? done : known)}
              {pending ? "+" : ""}
              {known > 0 && <span className="opacity-60"> / {clock(known)}</span>}
            </span>
          </div>

          <div className="relative h-1.5 w-full overflow-hidden rounded-full border border-line/40 bg-bg">
            <div
              className="absolute inset-y-0 left-0 rounded-full bg-gradient-to-r from-accent/90 to-accent transition-all duration-150"
              style={{ width: `${progress * 100}%` }}
            />
          </div>
        </div>
      </div>

      {!clips.length && <p className="font-mono text-[11px] text-muted">Озвучка готовится…</p>}
      {pending && clips.length > 0 && (
        <p className="font-mono text-[11px] text-muted">
          Озвучено частей: {clips.length} из {total}, остальные готовятся
        </p>
      )}
      {error && (
        <p role="alert" className="font-mono text-xs text-bad">
          {error}
        </p>
      )}
    </div>
  );
}
