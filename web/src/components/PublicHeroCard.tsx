import type { HeroPublic } from "../lib/types";
import PortraitPreview from "./PortraitPreview";

export default function PublicHeroCard({ hero }: { hero: HeroPublic }) {
  return (
    <section aria-label={`Герой: ${hero.name}`} className="card flex flex-wrap items-start gap-4 p-4">
      {hero.portrait_url && <PortraitPreview key={hero.portrait_url} url={hero.portrait_url} name={hero.name} />}
      <div className="min-w-0 flex-1 space-y-2">
        <h3 className="break-words font-heading text-lg font-bold text-ink">{hero.name}</h3>
        <div className="flex flex-wrap gap-x-3 text-xs text-muted">
          <span>Уровень {hero.level}</span>
          {hero.hp != null && hero.hp_max != null && <span>HP {hero.hp} / {hero.hp_max}</span>}
        </div>
        {hero.public_bio && <p className="whitespace-pre-wrap break-words text-sm text-ink">{hero.public_bio}</p>}
      </div>
    </section>
  );
}
