import { useEffect, useRef, useState } from "react";
import ActionButton from "../components/ActionButton";
import CustomSelect, { type SelectOption } from "../components/CustomSelect";
import { Field } from "../components/Form";
import { api } from "../lib/api";
import { TTS_VOICES, type Room, type VoiceStudioProfile } from "../lib/campaign";

const PROVIDERS: SelectOption[] = [
  { value: "gemini", label: "Gemini TTS (облако)" },
  { value: "voicestudio", label: "Voice Studio (локально)" },
];

function geminiVoices(): SelectOption[] {
  return TTS_VOICES.map((v) => ({
    value: v.id,
    label: v.name,
    sublabel: `${v.gender} - ${v.description}`,
    badge: v.id === "Fenrir" ? "ПО УМОЛЧАНИЮ" : v.gender.toUpperCase(),
    badgeTone: v.id === "Fenrir" ? ("accent" as const) : ("patina" as const),
  }));
}

function studioVoices(profiles: VoiceStudioProfile[]): SelectOption[] {
  if (!profiles.length) {
    return [
      {
        value: "demo0001",
        label: "Демо-голос (demo0001)",
        sublabel: "Voice Studio не подключен или нет сохраненных профилей",
        badge: "НЕДОСТУПЕН",
        badgeTone: "muted" as const,
      },
    ];
  }
  const order = (p: VoiceStudioProfile) => (p.is_demo ? 3 : p.kind === "clone" ? 1 : p.kind === "design" ? 2 : 4);
  return [...profiles]
    .sort((a, b) => order(a) - order(b) || a.name.localeCompare(b.name, "ru"))
    .map((p) => {
      const [badge, badgeTone] = p.is_demo
        ? (["ДЕМО", "muted"] as const)
        : p.kind === "design"
          ? (["ДИЗАЙН", "accent"] as const)
          : p.kind === "clone"
            ? (["КЛОН", "patina"] as const)
            : (["VOICESTUDIO", "muted"] as const);
      let sublabel: string;
      if (p.kind === "design") {
        const lang = p.language && p.language !== "Auto" ? `${p.language} · ` : "";
        sublabel = p.instruct ? `${lang}${p.instruct}` : p.language ? `Дизайн · ${p.language}` : "Голосовой дизайн";
      } else if (p.kind === "clone") {
        const sample = p.ref_text && (p.ref_text.length > 55 ? `${p.ref_text.slice(0, 55).trim()}…` : p.ref_text);
        sublabel = p.description || (sample ? `«${sample}»` : p.language ? `Клон · ${p.language}` : "Голосовой клон");
      } else {
        sublabel = p.description || p.language || "Voice Studio";
      }
      return { value: p.id, label: p.name, sublabel, badge, badgeTone };
    });
}

export default function MasterVoiceSettings({
  campaignId,
  room,
  onRoom,
  profiles,
}: {
  campaignId: string;
  room?: Room;
  onRoom?: (r: Room) => void;
  profiles: VoiceStudioProfile[];
}) {
  const { tts_enabled: enabled, tts_provider: provider = "gemini", tts_voice: savedVoice } = room?.settings ?? {};
  const save = async (body: Pick<Room["settings"], "tts_enabled" | "tts_provider" | "tts_voice">) => {
    const updated = await api<Room>(`/api/campaigns/${campaignId}`, { method: "PATCH", body });
    onRoom?.(updated);
  };
  const options = provider === "voicestudio" ? studioVoices(profiles) : geminiVoices();
  const voice = savedVoice || options[0].value;

  return (
    <section className="card flex flex-col gap-3 border border-line bg-surface p-5 sm:p-6" aria-label="Озвучка мастера">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-heading text-xl font-bold text-ink">Озвучка мастера</h2>
          <p className="text-xs text-muted">Вступление и новые ходы озвучиваются автоматически. Записи из истории можно прослушать вручную.</p>
        </div>
        <ActionButton
          className="btn-outline-copper"
          done={enabled ? "Озвучка выключена" : "Озвучка включена"}
          run={() => save({ tts_enabled: !enabled })}
        >
          {enabled ? "Выключить" : "Включить"}
        </ActionButton>
      </div>
      {enabled && (
        <>
          <Field label="Источник">
            <CustomSelect
              value={provider}
              options={PROVIDERS}
              onChange={async (val) => {
                if (val === provider) return;
                // голос другого источника не подходит: берём первый голос нового
                const next = val === "voicestudio" ? studioVoices(profiles)[0].value : "Fenrir";
                await save({ tts_provider: val, tts_voice: next });
              }}
              ariaLabel="Источник озвучки"
            />
          </Field>
          <Field label="Голос">
            <CustomSelect
              value={voice}
              options={options.some((option) => option.value === voice) ? options : [{ value: voice, label: voice }, ...options]}
              onChange={async (val) => {
                if (val === savedVoice) return;
                await save({ tts_voice: val });
              }}
              ariaLabel="Голос мастера"
            />
          </Field>
          <TtsTestButton provider={provider} voice={voice} />
        </>
      )}
    </section>
  );
}

function TtsTestButton({ provider, voice }: { provider: string; voice: string }) {
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const testAudio = async () => {
    if (playing && audioRef.current) {
      audioRef.current.pause();
      return;
    }
    setPlaying(true);
    setError(null);
    try {
      const { getToken } = await import("../lib/api");
      const res = await fetch(`/api/voice/tts-test?provider=${provider}&voice=${voice}`, {
        headers: { Authorization: `Bearer ${getToken() ?? ""}` },
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || "Ошибка сети");
      }
      const audio = new Audio(URL.createObjectURL(await res.blob()));
      audioRef.current = audio;
      audio.onended = () => setPlaying(false);
      audio.onerror = () => {
        setPlaying(false);
        setError("Не удалось воспроизвести аудио");
      };
      audio.onpause = () => setPlaying(false);
      await audio.play();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setPlaying(false);
    }
  };

  useEffect(() => () => audioRef.current?.pause(), []);

  return (
    <div className="flex flex-col gap-2">
      <button
        type="button"
        onClick={testAudio}
        className="flex w-max items-center justify-center gap-2 rounded border border-line bg-surface px-4 py-2 text-sm font-semibold text-ink shadow-sm transition-colors hover:bg-line/20"
      >
        {playing ? "⏹ Остановить проверку" : "▶ Проверить голос"}
      </button>
      {error && <p className="text-xs text-warn">{error}</p>}
    </div>
  );
}
