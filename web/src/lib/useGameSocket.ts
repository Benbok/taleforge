import { useEffect } from "react";
import { getToken } from "./api";
import { GameSocket, socketUrl } from "./socket";
import type { AudioState, Envelope } from "./types";
import { useGame } from "../stores/game";
import { toast } from "../stores/toasts";
import { sound } from "../game/sound";

export function sideEffects(e: Envelope, _sock?: Pick<GameSocket, "send">): void {
  if (e.type === "state.snapshot" || e.type === "scene.updated") {
    const game = useGame.getState();
    sound.setScene(game.scene, game.snapshot?.me.role === "master");
  }
  if (e.type === "state.snapshot") {
    const a = e.payload.audio;
    if (a) void sound.apply(a);
  }
  if (e.type === "audio.state") {
    const a: AudioState = e.payload;
    void sound.apply(a);
    if (a.cues?.length) void sound.cue(a.cues); // эффект — сразу, не дожидаясь загрузки новых петель
  }
  if (e.type === "audio.sfx_ready") void sound.generated(e.payload);
  if (e.type === "error") {
    const p = e.payload;
    if (p.code !== "unauthorized") toast.error(p.message || "сервер отклонил действие");
  }
  if (e.type === "campaign.plan") {
    // сбой подготовки сюжета — сразу говорим тому, кто запускает игру: без сюжета ИИ-мастер её не начнёт
    const plan = e.payload.plan as { status?: string; error?: string | null };
    if (plan?.status === "failed" && useGame.getState().actions.includes("campaign.end"))
      toast.error(`Сюжет не подготовлен${plan.error ? `: ${plan.error}` : ""}. Запустите генерацию заново на вкладке «Сюжет».`);
  }
  if (e.type === "knowledge.revealed") toast.info(`Вы узнали больше о: ${e.payload.name ?? "…"}`);
}

/** Одно соединение на вкладку и кампанию: открывается при входе на экран кампании, закрывается при уходе. */
export function useGameSocket(campaignId: string): void {
  useEffect(() => {
    useGame.getState().reset();
    const sock: GameSocket = new GameSocket({
      url: socketUrl(),
      token: getToken,
      campaignId,
      onEvent: (e) => {
        useGame.getState().apply(e);
        sideEffects(e, sock);
      },
      onStatus: (s, detail) => useGame.getState().setConnection(s, detail),
    });
    useGame.getState().setSocket(sock);
    sound.onError = (text) => toast.error(text);
    sock.start();
    return () => {
      sound.clearScene();
      sock.stop();
      // экран следующей кампании не должен даже на один кадр увидеть чат этой: иначе свежая озвучка отсюда
      // заиграет там, пока не придёт новый снимок
      useGame.getState().reset();
    };
  }, [campaignId]);
}
