import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Avatar from "../components/Avatar";
import CampaignHeroDetails from "../components/CampaignHeroDetails";
import type { HeroPublic, SeatState } from "../lib/types";
import { useGame } from "../stores/game";

const PARTY_STATUSES = new Set(["approved", "active", "dead"]);

export default function ScenarioParty({ campaignId, name }: { campaignId: string; name: string | null | undefined }) {
  const [open, setOpen] = useState(false);
  const heroes = useGame((s) => s.heroes);
  const seats = useGame((s) => s.seats);
  const seatsById = new Map(seats.map((seat) => [seat.id, seat]));
  const roster = Object.values(heroes)
    .filter((hero): hero is HeroPublic & { seat_id: string } => !!hero.seat_id && PARTY_STATUSES.has(hero.status))
    .sort((a, b) => (seatsById.get(a.seat_id)?.position ?? Number.MAX_SAFE_INTEGER) -
      (seatsById.get(b.seat_id)?.position ?? Number.MAX_SAFE_INTEGER));

  return (
    <>
      <button type="button" aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}
        className="btn inline-flex min-h-9 items-center gap-2 border-accent/35 bg-accent/10 px-3 text-xs font-semibold text-ink hover:border-accent">
        Отряд
        {roster.length > 0 && <span className="rounded-full bg-accent/15 px-1.5 py-0.5 font-mono text-[10px] text-accent">{roster.length}</span>}
      </button>
      {open && <PartyDialog campaignId={campaignId} title={name || "Состав отряда"} roster={roster} seats={seatsById}
        onClose={() => setOpen(false)} />}
    </>
  );
}

function PartyDialog({ campaignId, title, roster, seats, onClose }: {
  campaignId: string;
  title: string;
  roster: HeroPublic[];
  seats: ReadonlyMap<string, SeatState>;
  onClose: () => void;
}) {
  const me = useGame((s) => s.snapshot?.me);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = roster.find((hero) => hero.id === selectedId)
    ?? roster.find((hero) => hero.seat_id === me?.seat_id && !hero.dead)
    ?? roster[0];
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const details = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const element = dialog.current!;
    element.showModal();
    return () => {
      element.close();
      previous?.focus();
    };
  }, []);

  useEffect(() => {
    if (details.current) details.current.scrollTop = 0;
  }, [selected?.id]);

  return createPortal(
    <dialog ref={dialog} aria-labelledby={titleId}
      className="fixed inset-x-0 top-auto bottom-0 m-0 max-h-[92dvh] w-full max-w-none overflow-hidden rounded-t-2xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/65 backdrop:backdrop-blur-sm sm:inset-0 sm:m-auto sm:w-[min(94vw,64rem)] sm:rounded-2xl"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div className="flex max-h-[92dvh] min-h-0 flex-col">
        <header className="flex shrink-0 items-center justify-between gap-4 border-b border-line bg-linear-to-r from-accent/12 to-transparent px-4 py-3 sm:px-6 sm:py-4">
          <h2 id={titleId} className="min-w-0 break-words font-heading text-xl font-bold sm:text-2xl">{title}</h2>
          <button type="button" aria-label="Закрыть отряд" onClick={onClose} className="btn min-h-9 shrink-0 px-3 text-xs">Закрыть</button>
        </header>
        {selected ? (
          <div className="grid min-h-0 grid-rows-[auto_minmax(0,1fr)] sm:grid-cols-[15rem_minmax(0,1fr)] sm:grid-rows-[minmax(0,1fr)]">
            <ul aria-label="Герои отряда" className="flex gap-2 overflow-x-auto border-b border-line bg-raised/40 p-3 sm:flex-col sm:overflow-y-auto sm:border-r sm:border-b-0">
              {roster.map((hero) => {
                const seat = hero.seat_id ? seats.get(hero.seat_id) : undefined;
                const active = hero.id === selected.id;
                const health = hero.hp != null && hero.hp_max != null ? `${hero.hp} / ${hero.hp_max}` : null;
                return (
                  <li key={hero.id} className="w-40 shrink-0 sm:w-auto">
                    <button type="button" aria-pressed={active} onClick={() => setSelectedId(hero.id)}
                      className={`flex w-full items-center gap-2.5 rounded-xl border p-2.5 text-left transition-colors ${
                        active ? "border-accent/65 bg-accent/10" : "border-line bg-surface hover:border-accent/50"
                      }`}>
                      <span aria-hidden="true" className="shrink-0">
                        <Avatar name={hero.name} portraitUrl={hero.portrait_url} role="player" occupant={seat?.occupant_type ?? "human"}
                          presence={seat?.presence ?? null} size={34} />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-semibold text-ink">{hero.name}</span>
                        <span className="block truncate text-xs text-muted">{seat?.user_name || (seat?.occupant_type === "agent" ? "ИИ-игрок" : null)}</span>
                        <span className="block font-mono text-[10px] text-patina">
                          {hero.dead ? "Пал" : health ? `HP ${health}` : `Ур. ${hero.level}`}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            <div ref={details} className="min-h-0 min-w-0 overflow-y-auto p-3 sm:p-5">
              <CampaignHeroDetails campaignId={campaignId} hero={selected} />
            </div>
          </div>
        ) : <p className="px-4 py-8 text-center text-sm text-muted">В отряде пока нет героев.</p>}
      </div>
    </dialog>,
    document.body,
  );
}
