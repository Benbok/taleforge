import { useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, ApiError } from "../lib/api";
import CampaignCoverImage from "../components/CampaignCoverImage";
import { newRequestKey } from "../lib/authoring";
import type { CatalogEntryOut, LaunchReceipt, ScenarioGameReceipt } from "../lib/api.gen";

interface DifficultyBadge {
  label: string;
  badgeClass: string;
  dotClass: string;
}

const DIFFICULTY_MAP: Record<string, DifficultyBadge> = {
  easy: {
    label: "Лёгкая сложность",
    badgeClass: "border-diff-easy/25 bg-diff-easy/10 text-diff-easy",
    dotClass: "bg-diff-easy/80",
  },
  normal: {
    label: "Обычная сложность",
    badgeClass: "border-diff-normal/25 bg-diff-normal/10 text-diff-normal",
    dotClass: "bg-diff-normal/80",
  },
  hard: {
    label: "Высокая сложность",
    badgeClass: "border-diff-hard/25 bg-diff-hard/10 text-diff-hard",
    dotClass: "bg-diff-hard/80",
  },
  deadly: {
    label: "Смертельная сложность",
    badgeClass: "border-diff-deadly/25 bg-diff-deadly/10 text-diff-deadly",
    dotClass: "bg-diff-deadly/80",
  },
};

function getDifficultyBadge(raw?: unknown): DifficultyBadge {
  const key = typeof raw === "string" ? raw.toLowerCase().trim() : "normal";
  if (key === "easy" || key === "лёгкая") return DIFFICULTY_MAP.easy;
  if (key === "hard" || key === "сложная" || key === "трудная" || key === "высокая") return DIFFICULTY_MAP.hard;
  if (key === "deadly" || key === "смертельная") return DIFFICULTY_MAP.deadly;
  return DIFFICULTY_MAP.normal;
}

/** Вкладка «Миры»: опубликованные миры всех авторов. Запуск создаёт новую сессию и открывает её кабинет. */
export default function WorldsCatalog({ isAdmin }: { isAdmin: boolean }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  // Один ключ на один клик: двойной клик вернёт ту же игру, следующий запуск позже создаст новую.
  const key = useRef<{ version: string; key: string } | null>(null);
  const busy = useRef(false);

  const catalog = useQuery({
    queryKey: ["worlds-catalog"],
    queryFn: () => api<CatalogEntryOut[]>("/api/adventures/catalog"),
  });

  const launch = useMutation({
    mutationFn: (entry: CatalogEntryOut) => {
      if (key.current?.version !== entry.version_id) key.current = { version: entry.version_id, key: newRequestKey() };
      const url = entry.imported_adventure
        ? `/api/adventures/catalog/${entry.project_id}/games`
        : `/api/adventures/${entry.version_id}/games`;
      return api<LaunchReceipt | ScenarioGameReceipt>(url, { body: { request_key: key.current.key } });
    },
    onSettled: () => {
      busy.current = false;
    },
    onSuccess: async (receipt) => {
      key.current = null;
      await qc.invalidateQueries({ queryKey: ["my-campaigns"] });
      navigate(`/c/${receipt.campaign_id}/manage`);
    },
  });

  return (
    <div className="flex flex-col gap-6">
      <div className="border-b border-line pb-4">
        <h2 className="font-heading text-3xl font-semibold text-ink">Миры</h2>
        <p className="mt-1 text-sm text-muted font-ui">
          Опубликованные миры всех авторов. Запуск создаёт новую сессию мира, а настроить её можно в кабинете.
        </p>
      </div>

      {launch.error && (
        <p className="rounded-lg border border-bad/30 bg-ember-bg p-3 text-sm text-bad" role="alert">
          {launch.error instanceof ApiError ? launch.error.message : "не удалось запустить мир"}
        </p>
      )}

      {catalog.isError ? (
        <p role="alert" className="card p-6 text-sm text-bad">
          Не удалось загрузить миры. <button type="button" className="underline" onClick={() => void catalog.refetch()}>Попробовать снова</button>
        </p>
      ) : catalog.isLoading ? (
        <div className="card p-8 text-center text-muted font-mono text-sm">Загрузка каталога миров…</div>
      ) : !catalog.data || catalog.data.length === 0 ? (
        <div className="card p-8 text-center text-muted text-sm">
          Пока нет опубликованных миров. Мир появится здесь после импорта приключения или публикации в студии.
        </div>
      ) : (
        <div className="grid gap-6 md:grid-cols-2">
          {catalog.data.map((w) => {
            const intro = String(w.public_summary.intro ?? "");
            const diff = getDifficultyBadge(w.public_summary.difficulty);
            return (
              <article key={w.version_id} className="card flex flex-col justify-between overflow-hidden border-line bg-surface">
                {w.cover_thumbnail_url && (
                  <CampaignCoverImage
                    url={w.cover_thumbnail_url}
                    name={w.title}
                    className="aspect-video w-full border-b border-line-soft"
                  />
                )}
                <div className="flex flex-1 flex-col justify-between p-6">
                <div className="flex flex-col gap-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="font-mono text-xs tracking-widest text-muted">Автор: {w.author_name}</div>
                    <span
                      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${diff.badgeClass}`}
                      title={`Сложность кампании: ${diff.label}`}
                      aria-label={`Сложность кампании: ${diff.label}`}
                    >
                      <span className={`inline-block h-1.5 w-1.5 rounded-full ${diff.dotClass}`} aria-hidden="true" />
                      <span>{diff.label}</span>
                    </span>
                  </div>
                  <h3 className="font-heading text-3xl font-semibold text-ink">{w.title}</h3>
                  {intro && <p className="font-narration text-base leading-relaxed text-ink-2">{intro}</p>}
                </div>
                {isAdmin && (
                  <div className="mt-6 flex justify-end border-t border-line-soft pt-4">
                    <button
                      type="button"
                      className="btn btn-primary text-xs font-semibold"
                      disabled={launch.isPending}
                      onClick={() => {
                        if (busy.current) return;
                        busy.current = true;
                        launch.mutate(w);
                      }}
                    >
                      Запустить
                    </button>
                  </div>
                )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
