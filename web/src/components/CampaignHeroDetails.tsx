import { useQuery } from "@tanstack/react-query";
import UniversalHeroCard from "../builder/UniversalHeroCard";
import { api } from "../lib/api";
import type { HeroPublic } from "../lib/types";
import { universalCard } from "../lib/universal";
import PublicHeroCard from "./PublicHeroCard";

export default function CampaignHeroDetails({ campaignId, hero }: { campaignId: string; hero: HeroPublic }) {
  const full = useQuery({
    queryKey: ["character", campaignId, hero.id],
    queryFn: () => api<unknown>(`/api/campaigns/${campaignId}/characters/${hero.id}`),
  });
  const card = universalCard(full.data);
  if (card) return <UniversalHeroCard card={card} />;

  return (
    <>
      <PublicHeroCard hero={hero} />
      {full.isFetching && <p role="status" className="mt-2 text-xs text-muted">Загружаем полную карточку…</p>}
      {full.isError && <p role="status" className="mt-2 text-xs text-muted">Полная карточка недоступна.</p>}
    </>
  );
}
