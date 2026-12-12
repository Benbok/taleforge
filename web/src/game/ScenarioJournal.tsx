import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { ScenarioLogEntry } from "../lib/api.gen";

export default function ScenarioJournal({ campaignId }: { campaignId: string }) {
  const log = useQuery({
    queryKey: ["scenario-log", campaignId],
    queryFn: () => api<ScenarioLogEntry[]>(`/api/campaigns/${campaignId}/scenario-log`),
    staleTime: 0,
  });

  return (
    <section className="card min-h-0 flex-1 overflow-y-auto p-4 sm:p-6" aria-label="Журнал событий">
      <h2 className="font-heading text-xl font-semibold text-ink">Журнал событий</h2>
      {log.isPending && <p className="mt-3 text-sm text-muted" role="status">Загружаем события…</p>}
      {log.isError && <p className="mt-3 text-sm text-warn" role="alert">Журнал временно недоступен.</p>}
      {log.data?.length === 0 && <p className="mt-3 text-sm text-muted">Первый итог появится после завершения хода.</p>}
      {log.data && log.data.length > 0 && (
        <ol className="mt-4 divide-y divide-line">
          {log.data.map((entry) => (
            <li key={entry.round_number} className="grid gap-1 py-3 sm:grid-cols-[6rem_1fr]">
              <p className="text-xs font-medium text-patina">Окно {entry.round_number}</p>
              <div className="space-y-1 text-sm text-ink">
                <p>{entry.summary}</p>
                {entry.action && entry.action !== entry.summary && <p className="text-xs text-muted">{entry.action}</p>}
                {entry.roll_total != null && (
                  <p className="text-xs text-muted">Проверка {entry.roll_total} · {entry.roll_success ? "успех" : "провал"}</p>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
