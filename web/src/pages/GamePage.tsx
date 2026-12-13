import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import ConnectionBanner from "../components/ConnectionBanner";
import ScenarioChat from "../game/ScenarioChat";
import { canEnterTable, myHero } from "../game/hero";
import { api } from "../lib/api";
import type { CampaignHero } from "../lib/builder";
import type { Room } from "../lib/campaign";
import type { CampaignCard, HeroSheet, Theme } from "../lib/types";
import { useGameSocket } from "../lib/useGameSocket";
import { useGame } from "../stores/game";
import { useSession } from "../stores/session";

export default function GamePage() {
  const { id = "" } = useParams();
  const room = useQuery({
    queryKey: ["room", id], queryFn: () => api<Room>(`/api/campaigns/${id}`), refetchOnMount: "always",
  });
  const needsHero = room.data?.my_role === "player" && room.data.status !== "ended";
  const characters = useQuery({
    queryKey: ["characters", id], queryFn: () => api<CampaignHero[]>(`/api/campaigns/${id}/characters`),
    enabled: needsHero && room.isFetchedAfterMount,
    refetchOnMount: "always",
  });
  if ((room.isFetchedAfterMount && room.isError) || (needsHero && characters.isFetchedAfterMount && characters.isError)) {
    return <main className="mx-auto max-w-lg p-6"><p role="alert">Не удалось проверить готовность к игре.</p><Link to="/">На главную</Link></main>;
  }
  if (!room.data || !room.isFetchedAfterMount || (needsHero && !characters.isFetchedAfterMount)) {
    return <p role="status" className="p-6">Проверяем готовность к игре…</p>;
  }
  const seat = room.data.my_seat_id;
  const myCharacters = seat ? characters.data?.filter(hero => hero.seat_id === seat) ?? [] : [];
  const canWatch = room.data.status === "active" && myCharacters.length > 0 &&
    myCharacters.every(hero => hero.status === "dead" || hero.status === "retired");
  if (needsHero && !canWatch && !myCharacters.some(canEnterTable)) {
    return <Navigate to={`/c/${id}/hero`} replace />;
  }
  return <GameTable key={id} id={id} />;
}

function GameTable({ id }: { id: string }) {
  useGameSocket(id);
  const snapshot = useGame((s) => s.snapshot);
  const setTheme = useSession((s) => s.setTheme);
  const heroes = useGame((s) => s.heroes);
  const heroId = myHero(heroes, snapshot?.me.seat_id)?.id ?? null;

  useEffect(() => {
    if (!heroId) {
      useGame.getState().setSheet(null);
      return;
    }
    api<HeroSheet>(`/api/campaigns/${id}/characters/${heroId}`).then(
      (h) => useGame.getState().setSheet(h),
      () => useGame.getState().setSheet(null),
    );
  }, [id, heroId, snapshot]);

  const campaignTheme = useQuery({ queryKey: ["theme", id], queryFn: () => api<Theme>(`/api/campaigns/${id}/theme`) });
  useEffect(() => {
    if (campaignTheme.data) setTheme(campaignTheme.data);
  }, [campaignTheme.data, setTheme]);
  useEffect(
    () => () => {
      api<Theme>("/api/theme").then(useSession.getState().setTheme, () => undefined);
    },
    [],
  );

  const cards = useQuery({ queryKey: ["my-campaigns"], queryFn: () => api<CampaignCard[]>("/api/me/campaigns") });
  const card = cards.data?.find((c) => c.id === id);
  const master = snapshot?.me.role === "master";
  const manage = !!card?.is_owner || master;

  if (!snapshot) return <ConnectionBanner />;
  if (snapshot.campaign.ruleset_id !== "universal") return <p role="alert">Эта кампания использует неподдерживаемые правила.</p>;
  return <ScenarioChat campaignId={id} canManage={manage} />;
}
