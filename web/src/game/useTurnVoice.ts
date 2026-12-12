import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../lib/api";
import type { ChatMessage, VoiceData } from "../lib/types";

export function useTurnVoice(
  campaignId: string | undefined,
  message: ChatMessage,
  enabled: boolean,
) {
  const data = message.data;
  const clips = useMemo(
    () => (data?.voices ?? (data?.voice ? [data.voice] : [])).filter((v): v is VoiceData => Boolean(v)),
    [data?.voices, data?.voice],
  );
  const voiceParts = data?.voice_parts;

  const [asked, setAsked] = useState(false);
  const [revoicing, setRevoicing] = useState(false);
  const [requestError, setRequestError] = useState(false);
  const baselineRef = useRef<string | null>(null);

  const allFailed = voiceParts === 0 && clips.length === 0;
  const hasPlayer = clips.length > 0 || (voiceParts !== undefined && voiceParts > 0);
  const isPendingParts = voiceParts !== undefined && voiceParts > 0 && clips.length < voiceParts;
  const waiting = (asked || revoicing) && !hasPlayer && !allFailed && !requestError;

  const clipSignature = clips.map((c) => c.id).join(",");

  useEffect(() => {
    if (!revoicing) return;
    if (allFailed) {
      setRevoicing(false);
      setAsked(false);
      setRequestError(true);
      baselineRef.current = null;
      return;
    }
    if (clips.length > 0 && clipSignature !== baselineRef.current) {
      setRevoicing(false);
      baselineRef.current = null;
    }
  }, [revoicing, allFailed, clips.length, clipSignature]);

  useEffect(() => {
    if (!allFailed || !asked) return;
    setAsked(false);
    setRevoicing(false);
    setRequestError(true);
  }, [allFailed, asked]);

  useEffect(() => {
    if (!waiting && !revoicing) return;
    const timeout = window.setTimeout(() => {
      setAsked(false);
      setRevoicing(false);
      setRequestError(true);
      baselineRef.current = null;
    }, 90_000);
    return () => window.clearTimeout(timeout);
  }, [waiting, revoicing]);

  const markPlaybackStarted = useCallback(() => {
    setAsked(false);
  }, []);

  const triggerVoice = useCallback(
    async (force = false) => {
      if (!campaignId || !enabled) return;
      setAsked(true);
      setRequestError(false);
      if (force) {
        baselineRef.current = clipSignature;
        setRevoicing(true);
      }
      const query = force ? "?force=true" : "";
      try {
        await api(`/api/campaigns/${campaignId}/messages/${message.id}/voice${query}`, {
          method: "POST",
        });
      } catch {
        setAsked(false);
        setRevoicing(false);
        baselineRef.current = null;
        setRequestError(true);
      }
    },
    [campaignId, enabled, message.id, clipSignature],
  );

  return {
    clips,
    voiceParts,
    hasPlayer,
    waiting,
    revoicing,
    isPendingParts,
    allFailed,
    requestError,
    // Запускаем автопроигрывание только у пользователя, который сам нажал «Озвучить» или «Переозвучить».
    autoPlay: asked,
    markPlaybackStarted,
    triggerVoice,
  };
}
