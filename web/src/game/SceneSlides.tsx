import { useEffect, useMemo, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import Avatar from "../components/Avatar";
import { api } from "../lib/api";
import type { Room } from "../lib/campaign";
import type { ChatMessage, HeroPublic, JournalBlock } from "../lib/types";
import { useSession } from "../stores/session";
import RichText from "./RichText";
import ScenarioDiceCard from "./ScenarioDiceCard";
import VoiceClip from "./VoiceClip";
import { useTurnVoice } from "./useTurnVoice";

type Beat = {
  key: string;
  block: JournalBlock;
};

type Props = {
  campaignId: string;
  message: ChatMessage;
  heroes: Record<string, HeroPublic>;
  fullscreen?: boolean;
  onToggleFullscreen?: () => void;
};

function speakerOf(block: JournalBlock): string {
  return "speaker" in block ? block.speaker : "";
}

function actionOf(block: JournalBlock): string {
  return "action" in block ? (block.action ?? "") : "";
}

function groupSceneBeats(message: ChatMessage): Beat[] {
  const raw: JournalBlock[] =
    message.data?.slides?.length
      ? message.data.slides
      : message.data?.journal?.length
        ? message.data.journal
        : message.content
            .split(/\r?\n\s*\r?\n+/)
            .map((part) => part.trim())
            .filter(Boolean)
            .map((text) => ({ role: "narration", text }));

  const beats: Beat[] = [];
  for (let index = 0; index < raw.length; index++) {
    const block = raw[index];
    const prev = beats.at(-1);
    const sameSpeaker =
      prev &&
      prev.block.role === block.role &&
      speakerOf(prev.block) === speakerOf(block) &&
      (prev.block.speaker_id ?? "") === (block.speaker_id ?? "") &&
      actionOf(prev.block) === actionOf(block);
    if (sameSpeaker && prev) {
      prev.block = { ...prev.block, text: `${prev.block.text}\n\n${block.text}` };
    } else {
      beats.push({
        key: `${message.id}:${index}`,
        block,
      });
    }
  }
  return beats;
}

export default function SceneSlides({
  campaignId,
  message,
  heroes,
  fullscreen = false,
  onToggleFullscreen,
}: Props) {
  const beats = useMemo(() => groupSceneBeats(message), [message]);
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (boxRef.current) boxRef.current.scrollTop = 0;
  }, [message.id]);

  if (!beats.length) return null;

  return (
    <section
      aria-label="Сцена текущего хода"
      className={`flex flex-1 flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-sm lg:min-h-0 lg:max-h-none ${
        fullscreen ? "min-h-0 max-h-none" : "min-h-[45dvh] max-h-[70dvh]"
      }`}
    >
      <StageControlsBar
        key={message.id}
        campaignId={campaignId}
        message={message}
        fullscreen={fullscreen}
        onToggleFullscreen={onToggleFullscreen}
      />
      <div ref={boxRef} className="min-h-0 flex-1 overflow-y-auto bg-linear-to-b from-raised/35 to-surface px-4 py-5 sm:px-7 sm:py-6">
        <div className={`mx-auto flex w-full flex-col gap-4 ${fullscreen ? "max-w-[54rem]" : "max-w-[48rem]"}`}>
          {message.data?.roll && <ScenarioDiceCard roll={message.data.roll} />}
          {beats.map((beat) => {
            const { block } = beat;
            const isNpc = block.role === "npc";
            const isHero = block.role === "hero";
            const isMasterPrompt = block.role === "master";
            const isDialogue = isNpc || isHero;
            const speaker = "speaker" in block && block.speaker ? block.speaker : "Мастер";
            const hero = isHero
              ? block.speaker_id
                ? heroes[block.speaker_id]
                : Object.values(heroes).find(({ name }) => name === speaker)
              : undefined;

            if (isDialogue) {
              return (
                <article
                  key={beat.key}
                  className="tf-pop rounded-xl border border-accent/25 bg-raised/70 p-3.5 sm:p-4"
                >
                  <div className="flex items-center gap-2.5">
                    <Avatar
                      name={speaker}
                      role="player"
                      occupant={isHero ? "human" : "agent"}
                      presence={null}
                      size={36}
                      portraitUrl={block.portrait_url ?? hero?.portrait_url}
                    />
                    <div>
                      <p className="font-heading text-sm font-semibold text-ink">{speaker}</p>
                      <p className="text-[11px] text-patina">{isHero ? "Заявка отряда" : "Персонаж сцены"}</p>
                    </div>
                  </div>
                  <div className="mt-2.5 whitespace-pre-line break-words font-narration text-base leading-[1.6] text-ink sm:text-[1.0625rem]">
                    <RichText text={block.text} />
                  </div>
                </article>
              );
            }

            if (isMasterPrompt) {
              return (
                <article
                  key={beat.key}
                  className="tf-pop rounded-xl border-l-4 border-accent bg-accent/8 px-4 py-3"
                >
                  <p className="text-xs font-semibold uppercase tracking-wide text-accent">Мастер · игрокам</p>
                  <div className="mt-1.5 whitespace-pre-line break-words text-sm font-medium leading-relaxed text-ink sm:text-base">
                    <RichText text={block.text} />
                  </div>
                </article>
              );
            }

            return (
              <article key={beat.key} className="tf-pop space-y-2 border-b border-line/60 pb-4 last:border-b-0 last:pb-0">
                <div className="flex items-center gap-2.5">
                  <Avatar name="Мастер" role="master" occupant="agent" presence={null} size={32} />
                  <p className="text-xs font-semibold uppercase tracking-wide text-patina">Повествование</p>
                </div>
                <div className="whitespace-pre-line break-words font-narration text-base leading-[1.65] text-ink sm:text-[1.0625rem]">
                  <RichText text={block.text} />
                </div>
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}

function StageControlsBar({
  campaignId,
  message,
  fullscreen,
  onToggleFullscreen,
}: {
  campaignId: string;
  message: ChatMessage;
  fullscreen: boolean;
  onToggleFullscreen?: () => void;
}) {
  const isAdmin = useSession((s) => Boolean(s.user && s.user.platform_role !== "player"));
  const room = useQuery({
    queryKey: ["room", campaignId],
    queryFn: () => api<Room>(`/api/campaigns/${campaignId}`),
    staleTime: 30_000,
  });

  const enabled = room.data?.settings.tts_enabled === true;
  const {
    clips,
    voiceParts,
    hasPlayer,
    waiting,
    revoicing,
    isPendingParts,
    allFailed,
    requestError,
    voiceError,
    autoPlay,
    markPlaybackStarted,
    triggerVoice,
  } = useTurnVoice(campaignId, message, enabled);

  if (!enabled && !onToggleFullscreen) return null;

  return (
    <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-line bg-raised/60 px-4 py-2 sm:px-7">
      <div className="min-w-0 flex-1">
        {enabled &&
          (hasPlayer && !revoicing ? (
            <div className="flex min-w-0 flex-wrap items-center justify-between gap-2.5">
              <div className="min-w-0 flex-1">
                <VoiceClip
                  key={clips[0]?.id ?? "pending"}
                  clips={clips}
                  expected={voiceParts}
                  autoPlay={autoPlay}
                  onPlaybackStart={markPlaybackStarted}
                  compactOnMobile
                  caption="Озвучка хода"
                />
              </div>
              {isAdmin && (
                <button
                  type="button"
                  className="btn min-h-8 shrink-0 px-2.5 py-1 text-xs"
                  disabled={isPendingParts}
                  onClick={() => void triggerVoice(true)}
                  aria-label={isPendingParts ? "Переозвучка недоступна во время подготовки" : "Переозвучить весь ход"}
                >
                  ↻ Переозвучить
                </button>
              )}
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                className="btn min-h-9 px-3 py-1.5 text-xs"
                disabled={waiting || revoicing}
                onClick={() => void triggerVoice(revoicing)}
                aria-label={
                  revoicing
                    ? "Переозвучиваем ход"
                    : waiting
                      ? "Готовим озвучку хода"
                      : "Озвучить весь ход"
                }
              >
                <span>
                  {revoicing
                    ? "Переозвучиваем…"
                    : waiting
                      ? "Готовим озвучку…"
                      : requestError || allFailed
                        ? "Не вышло, ещё раз"
                        : "🔊 Озвучить весь ход"}
                </span>
              </button>
              {!waiting && !revoicing && (requestError || allFailed) && (
                <span role="alert" className="text-xs text-warn">
                  {voiceError ?? "Ошибка озвучки"}
                </span>
              )}
            </div>
          ))}
      </div>
      {onToggleFullscreen && (
        <button
          type="button"
          onClick={onToggleFullscreen}
          className="btn min-h-8 shrink-0 px-2.5 py-1 text-xs"
          aria-pressed={fullscreen}
          aria-label={fullscreen ? "Свернуть сцену" : "Открыть сцену на весь экран"}
        >
          {fullscreen ? "✕ Свернуть" : "⛶ На весь экран"}
        </button>
      )}
    </div>
  );
}
