import type { ScenarioRollResult } from "../lib/api.gen";

export default function ScenarioDiceCard({ roll, difficulty, actor }: {
  roll?: ScenarioRollResult;
  difficulty?: number | null;
  actor?: string | null;
}) {
  const target = roll?.difficulty ?? difficulty;
  const name = roll?.actor_name ?? actor;
  const outcome = roll?.critical ? "Критический успех" : roll?.critical_failure ? "Критический провал"
    : roll?.success ? "Успех" : "Провал";
  return (
    <section aria-label={roll ? "Результат броска d20" : "Проверка перед броском"}
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-line bg-raised px-3 py-2.5 sm:gap-x-4">
      <div className="relative isolate grid size-14 shrink-0 place-items-center text-accent">
        <svg viewBox="0 0 54 54" fill="none" aria-hidden="true" className="absolute inset-0 size-full">
          <path d="M27 3 49 15.5v23L27 51 5 38.5v-23L27 3Z" className="fill-accent/8" stroke="currentColor" />
          <path d="M27 3 13 37h28L27 3ZM5 15.5 13 37 5 38.5M49 15.5 41 37l8 1.5M13 37l14 14 14-14" stroke="currentColor" opacity=".4" />
        </svg>
        <span className={`relative font-mono font-semibold tabular-nums ${roll ? "text-xl text-ink" : "text-xs"}`}>
          {roll?.natural ?? "d20"}
        </span>
      </div>
      <div className="min-w-0 flex-1 basis-36">
        <p className="font-mono text-[11px] font-semibold uppercase tracking-wider text-patina">
          {roll ? (roll.auto_rolled ? "Автобросок" : "Бросок d20") : "Проверка · d20"}
        </p>
        <p className="mt-0.5 text-xs text-ink-2">
          {name && <span className="break-words">{name} · </span>}
          {target != null ? `Сложность ${target}` : "Ожидаем результат"}
        </p>
      </div>
      {roll && (
        <div className="flex shrink-0 items-center gap-2.5 border-l border-accent/30 pl-3">
          {roll.modifier !== 0 && <span aria-label="Модификатор" className="font-mono text-xs text-muted tabular-nums">
            {roll.modifier < 0 ? `−${-roll.modifier}` : `+${roll.modifier}`}
          </span>}
          <div>
            <p className="font-mono text-xl leading-none font-semibold text-ink tabular-nums">{roll.total}</p>
            <p className={`mt-0.5 text-[11px] font-semibold ${roll.success ? "text-patina" : "text-warn"}`}>{outcome}</p>
          </div>
        </div>
      )}
    </section>
  );
}
