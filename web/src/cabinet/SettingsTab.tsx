import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import ActionButton from "../components/ActionButton";
import { Field, Segmented } from "../components/Form";
import BriefForm from "./BriefForm";
import CampaignCoverStudio from "./CampaignCoverStudio";
import GeneratedSfx from "./GeneratedSfx";
import { api } from "../lib/api";
import {
  cleanBrief,
  DIFFICULTY_RU,
  LEVELING_HINT,
  LEVELING_RU,
  splitThemes,
  type Brief,
  type CampaignOptions,
  type Room,
} from "../lib/campaign";

const RANDOM_RU = { auto: "Мир живёт сам", manual: "Только по воле мастера" };
const RANDOM_HINT = {
  auto: "Пока идёт игровое время, сервер сам бросает встречи, события и находки по таблицам места. Исход бывает и плохим.",
  manual: "Случайности бывают, только когда мастер сам решает бросить.",
};

/** Настройки кампании для владельца стола. */
export default function SettingsTab({ room, onRoom }: { room: Room; onRoom: (r: Room) => void }) {
  const navigate = useNavigate();
  const st = room.settings;
  const scenario = room.scenario;
  const opts = useQuery({
    queryKey: ["campaign-options"],
    queryFn: () => api<CampaignOptions>("/api/campaign-options"),
    enabled: !scenario,
  });
  const legacyRules = !scenario && room.ruleset_id !== "universal";
  const timerLocked = room.status === "ended" || scenario?.status === "finished";
  const [collectDraft, setCollectDraft] = useState<string | null>(null);
  const collectText = collectDraft ?? String(scenario?.collect_duration_sec ?? "");
  const [f, setF] = useState({
    difficulty: room.difficulty,
    leveling: st.leveling ?? "xp",
    random_events: st.random_events ?? "auto",
    turn_timeout_sec: st.turn_timeout_sec ?? 300,
    excluded: (st.excluded_themes ?? []).join(", "),
  });
  const [brief, setBrief] = useState<Brief>(room.brief ?? {});
  const set = (patch: Partial<typeof f>) => setF((x) => ({ ...x, ...patch }));

  async function save() {
    const collectDuration = Number(collectText);
    const saveTimer = scenario && !timerLocked && (collectDraft !== null && collectDuration !== scenario.collect_duration_sec);
    if (saveTimer && (!Number.isInteger(collectDuration) || collectDuration < 1 || collectDuration > 3600)) {
      throw new Error("Укажите целое число секунд от 1 до 3600");
    }
    onRoom(
      await api<Room>(`/api/campaigns/${room.id}`, {
        method: "PATCH",
        body: {
          ...(saveTimer ? { collect_duration_sec: collectDuration } : {}),
          ...(legacyRules ? {
            difficulty: f.difficulty,
            leveling: f.leveling,
            random_events: f.random_events,
            turn_timeout_sec: f.turn_timeout_sec,
            excluded_themes: splitThemes(f.excluded),
          } : {}),
          ...(!scenario ? { brief: cleanBrief(brief) } : {}),
        },
      }),
    );
    setCollectDraft(null);
  }

  return (
    <div className="flex flex-col gap-6">
      {/* General Settings */}
      <section className="card p-5 sm:p-6 border border-line bg-surface flex flex-col gap-5">
        <div className="border-b border-line pb-3">
          <h2 className="font-heading text-xl font-bold text-ink">Основные параметры стола</h2>
        </div>

        {legacyRules && (
        <Field label="Сложность вызовов">
          <Segmented
            label="Сложность"
            value={f.difficulty}
            options={Object.entries(DIFFICULTY_RU)}
            onChange={(difficulty) => set({ difficulty })}
          />
        </Field>
        )}

        {legacyRules && (
        <Field label="Рост уровней" hint={LEVELING_HINT[f.leveling]}>
          <Segmented
            label="Рост уровней"
            value={f.leveling}
            options={Object.entries(LEVELING_RU)}
            onChange={(v) => set({ leveling: v as "xp" | "milestone" })}
          />
        </Field>
        )}

        {legacyRules && (
        <Field label="Случайности в пути" hint={RANDOM_HINT[f.random_events]}>
          <Segmented
            label="Случайности в пути"
            value={f.random_events}
            options={Object.entries(RANDOM_RU)}
            onChange={(v) => set({ random_events: v as "auto" | "manual" })}
          />
        </Field>
        )}

        {legacyRules && (
          <Field label="Время на ход в бою (сек)" hint="От 30 до 300 секунд.">
            <input
              className="field font-mono text-sm"
              type="number"
              min={30}
              max={300}
              value={f.turn_timeout_sec}
              onChange={(e) => set({ turn_timeout_sec: Number(e.target.value) })}
            />
          </Field>
        )}

        {scenario && (
          <Field label="Окно сбора реплик (сек)" hint={timerLocked
            ? "Партия завершена."
            : "Таймер подачи заявок. При изменении текущее окно пересчитывается с момента его открытия."}>
            <input
              className="field font-mono text-sm"
              type="number"
              min={1}
              max={3600}
              step={1}
              disabled={timerLocked}
              value={timerLocked ? scenario.collect_duration_sec : collectText}
              onChange={(e) => setCollectDraft(e.target.value)}
            />
          </Field>
        )}

        {legacyRules && (
        <Field label="Запретные темы" hint="Укажите через запятую: мастер гарантированно не коснётся этих тем.">
          <input
            className="field text-sm"
            value={f.excluded}
            onChange={(e) => set({ excluded: e.target.value })}
          />
        </Field>
        )}
      </section>

      <CampaignCoverStudio
        endpoint={`/api/campaigns/${room.id}/cover`}
        name={room.name}
        unsaved={false}
      />

      {/* Sound */}
      <section className="card p-5 sm:p-6 border border-line bg-surface flex flex-col gap-3" aria-label="Звук">
        <div className="border-b border-line pb-3">
          <h2 className="font-heading text-xl font-bold text-ink">Звуковое сопровождение</h2>
          <p className="text-xs text-muted">
            ИИ-мастер сам включает мелодию, ритм и атмосферу из библиотеки «Звук» по ходу сцен. Дорожки загружает
            Admin. Выключено — мастер не тратит на звук ни одного токена.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <span className={`font-mono text-xs ${st.audio_enabled ? "text-patina-hi" : "text-muted"}`}>
            {st.audio_enabled ? "● включено" : "○ выключено"}
          </span>
          <ActionButton
            className="btn-outline-copper"
            done={st.audio_enabled ? "Звук выключен: у игроков он смолкнет сразу" : "Звук включён: мастер начнёт вести его со следующего хода"}
            run={async () =>
              onRoom(
                await api<Room>(`/api/campaigns/${room.id}`, {
                  method: "PATCH",
                  body: { audio_enabled: !st.audio_enabled },
                }),
              )
            }
          >
            {st.audio_enabled ? "Выключить звук" : "Включить звук"}
          </ActionButton>
        </div>
      </section>


      <GeneratedSfx room={room} onRoom={onRoom} />

      {!scenario && (
        <section className="card p-5 sm:p-6 border border-line bg-surface flex flex-col gap-4">
          <div className="border-b border-line pb-3">
            <h2 className="font-heading text-xl font-bold text-ink">Анкета приключения и ожидания игроков</h2>
            <p className="text-xs text-muted">
              Настройки влияют на последующие редакции сюжета и фокус повествования мастера
            </p>
          </div>

          {opts.data ? (
            <BriefForm brief={brief} opts={opts.data.brief} onChange={setBrief} />
          ) : (
            <p className="text-muted font-mono text-xs">Загрузка опций анкеты…</p>
          )}
        </section>
      )}

      {/* Save Button */}
      <div>
        <ActionButton
          primary
          className="font-mono text-xs tracking-wider"
          run={save}
          done="Настройки стола успешно сохранены"
        >
          СОХРАНИТЬ НАСТРОЙКИ СТОЛА
        </ActionButton>
      </div>

      {/* Danger Zone */}
      <section className="card p-5 sm:p-6 border border-bad/50 bg-bad/5 flex flex-col items-start gap-3">
        <div>
          <h2 className="font-heading text-xl font-bold text-bad">Опасная зона · Удаление кампании</h2>
          <p className="mt-1 text-xs sm:text-sm text-muted">
            Безвозвратно удаляет журнал чата, сюжетную арку и прогресс за столом.
            Персонажи игроков в их профилях сохранятся.
          </p>
        </div>

        <ActionButton
          danger
          className="font-mono text-xs"
          confirm={{
            title: `Удалить кампанию «${room.name}»?`,
            description:
              "Журнал чата, сюжетная арка и прогресс за столом будут удалены безвозвратно. Герои игроков в их профилях сохранятся.",
            confirmLabel: "Удалить кампанию",
            danger: true,
          }}
          run={async () => {
            await api(`/api/campaigns/${room.id}`, { method: "DELETE" });
            navigate("/", { replace: true });
          }}
          done="Кампания удалена"
        >
          УДАЛИТЬ КАМПАНИЮ НАВСЕГДА
        </ActionButton>
      </section>
    </div>
  );
}
