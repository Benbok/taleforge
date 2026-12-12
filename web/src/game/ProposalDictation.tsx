import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { clock, transcribeVoice, useRecorder } from "./voice";

export default function ProposalDictation({ campaignId, onTranscript }: {
  campaignId: string;
  onTranscript: (text: string) => void;
}) {
  const voice = useQuery({
    queryKey: ["voice"],
    queryFn: () => api<{ enabled: boolean }>("/api/voice"),
    staleTime: 5 * 60_000,
  });
  const [transcribing, setTranscribing] = useState(false);
  const request = useRef<AbortController | null>(null);
  const receiveTranscript = useRef(onTranscript);
  receiveTranscript.current = onTranscript;
  useEffect(() => () => request.current?.abort(), []);

  const recorder = useRecorder(async (blob) => {
    const controller = new AbortController();
    request.current = controller;
    setTranscribing(true);
    try {
      const text = await transcribeVoice(campaignId, blob, controller.signal);
      if (!controller.signal.aborted) receiveTranscript.current(text);
    } catch (error) {
      if (!controller.signal.aborted) recorder.setError(error instanceof Error ? error.message : String(error));
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setTranscribing(false);
      }
    }
  });

  if (!voice.data?.enabled) return null;

  const recording = recorder.state === "recording";
  const starting = recorder.state === "starting";
  const label = recording ? "Остановить запись" : starting ? "Включаем микрофон…" : transcribing ? "Распознаём речь…" : "Диктовать";

  return (
    <div className="min-w-0 space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className={`btn inline-flex items-center gap-2 px-3 py-2 text-sm disabled:opacity-50 ${recording ? "border-bad text-bad" : ""}`}
          disabled={starting || transcribing}
          aria-label={label}
          onClick={recording ? recorder.stop : recorder.start}
        >
          {recording ? <span aria-hidden="true" className="font-mono">■ {clock(recorder.seconds)}</span> : (
            <>
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
                <rect x="9" y="2" width="6" height="12" rx="3" />
                <path d="M5 10a7 7 0 0 0 14 0M12 17v5" />
              </svg>
              <span>{label}</span>
            </>
          )}
        </button>
        {recording && <button type="button" className="btn px-3 py-2 text-sm" onClick={recorder.cancel}>Отмена</button>}
      </div>
      {recorder.error && <p className="text-xs text-bad" role="alert">{recorder.error}</p>}
    </div>
  );
}
