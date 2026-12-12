import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError } from "../../lib/api";
import { authorKeys, newRequestKey } from "../../lib/authoring";
import { useSession } from "../../stores/session";
import AdventureGraph from "./AdventureGraph";
import AdventureGraphEditor from "./AdventureGraphEditor";
import {
  isV2Document,
  validateAdventureDocument,
  type AdventureDocument,
} from "./adventureDocument";

type ScenarioGameReceipt = {
  session_id: string;
  campaign_id: string;
  url: string;
};

type ProjectDocumentResponse = {
  id: string;
  revision: number;
  title: string;
  document: AdventureDocument;
};

function conflictRevisionOf(error: unknown): number | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const detail = (error.data as { detail?: { current_revision?: unknown } } | undefined)?.detail;
  return typeof detail?.current_revision === "number" ? detail.current_revision : null;
}

export default function ImportedAdventureProject({ projectId }: { projectId: string }) {
  const ownerId = useSession((state) => state.user?.id);
  const client = useQueryClient();
  const navigate = useNavigate();
  const [turnLimit, setTurnLimit] = useState(30);
  const [collectSec, setCollectSec] = useState(120);
  const [votingSec, setVotingSec] = useState(60);
  const [rollSec, setRollSec] = useState(60);
  const [players, setPlayers] = useState(4);
  const [requestKey, setRequestKey] = useState(() => newRequestKey());
  const [editedDoc, setEditedDoc] = useState<AdventureDocument | null>(null);
  const [baseRevision, setBaseRevision] = useState<number | null>(null);

  const queryKey = ["author", projectId, "adventure-document", ownerId] as const;

  const source = useQuery({
    queryKey,
    queryFn: () => api<ProjectDocumentResponse>(`/api/author/projects/${projectId}/adventure-document`),
  });

  const activeDoc = editedDoc ?? source.data?.document ?? null;
  const activeRevision = baseRevision ?? source.data?.revision ?? 1;
  const isV2 = activeDoc ? isV2Document(activeDoc) : false;
  const isDirty = Boolean(editedDoc && source.data && editedDoc !== source.data.document);
  const docIssues = activeDoc && isV2 ? validateAdventureDocument(activeDoc) : [];

  const save = useMutation({
    mutationFn: ({ revision, document }: { revision: number; document: AdventureDocument }) =>
      api<ProjectDocumentResponse>(`/api/author/projects/${projectId}/adventure-document`, {
        method: "PUT",
        body: { expected_revision: revision, document },
      }),
    onSuccess: (saved, submitted) => {
      setBaseRevision(saved.revision);
      setEditedDoc((current) => (current === submitted.document ? null : current));
      client.setQueryData(queryKey, saved);
      void client.invalidateQueries({ queryKey: authorKeys.project(projectId, "summary") });
      void client.invalidateQueries({ queryKey: authorKeys.projects });
    },
  });

  const launch = useMutation({
    mutationFn: () =>
      api<ScenarioGameReceipt>(`/api/author/projects/${projectId}/scenario-games`, {
        body: {
          request_key: requestKey,
          ...(isV2 ? {} : { turn_limit: turnLimit }),
          collect_duration_sec: collectSec,
          voting_duration_sec: votingSec,
          roll_duration_sec: rollSec,
          players,
        },
      }),
    onSuccess: (receipt) => {
      setRequestKey(newRequestKey());
      navigate(`/c/${receipt.campaign_id}/manage`);
    },
  });

  const launchError =
    launch.error instanceof ApiError
      ? launch.error.message
      : launch.error
        ? "Не удалось создать тестовую игру."
        : null;

  const conflictRev = conflictRevisionOf(save.error);

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-4 p-4 sm:p-6">
      {source.isPending && (
        <p role="status" className="text-sm text-muted">
          Загружаем приключение…
        </p>
      )}
      {source.isError && (
        <div role="alert" className="flex items-center gap-3 text-sm text-bad">
          Не удалось открыть приключение.
          <button type="button" onClick={() => void source.refetch()} className="btn px-3 py-2">
            Повторить
          </button>
        </div>
      )}
      {activeDoc && source.data && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-muted">
              Проект из JSON · Исходная ревизия {activeRevision}
              {isDirty ? " · Есть несохранённые правки" : ""}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <a
                download="adventure.json"
                href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(activeDoc, null, 2))}`}
                className="btn px-4 py-2"
              >
                Скачать JSON
              </a>
              {isV2 && (
                <button
                  type="button"
                  disabled={!isDirty || docIssues.length > 0 || save.isPending}
                  onClick={() => save.mutate({ revision: activeRevision, document: activeDoc })}
                  className="btn btn-primary px-4 py-2 disabled:opacity-50"
                >
                  {save.isPending ? "Сохраняем…" : "Сохранить ревизию"}
                </button>
              )}
              <button
                type="button"
                disabled={launch.isPending || isDirty}
                onClick={() => launch.mutate()}
                className="btn btn-primary px-4 py-2 disabled:opacity-50"
                title={isDirty ? "Сначала сохраните правки, чтобы запустить обновлённую ревизию" : undefined}
              >
                {launch.isPending ? "Создаём игру…" : "Тестовая игра"}
              </button>
            </div>
          </div>

          {save.error && (
            <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border border-bad/40 bg-ember-bg p-3 text-sm text-bad">
              <span>
                {save.error instanceof ApiError ? save.error.message : "Не удалось сохранить ревизию."}
                {conflictRev !== null ? ` (Сохранена ревизия ${conflictRev})` : ""}
              </span>
              {conflictRev !== null && (
                <button
                  type="button"
                  onClick={async () => {
                    const fresh = await source.refetch();
                    if (fresh.data) {
                      setBaseRevision(fresh.data.revision);
                      setEditedDoc(null);
                      save.reset();
                    }
                  }}
                  className="btn px-3 py-1 text-xs text-ink"
                >
                  Загрузить ревизию {conflictRev}
                </button>
              )}
            </div>
          )}

          {save.isSuccess && !isDirty && (
            <p role="status" className="text-sm text-ink-2">
              Сохранена новая ревизия {activeRevision}.
            </p>
          )}

          <section
            className={`card grid gap-3 p-4 ${isV2 ? "sm:grid-cols-4" : "sm:grid-cols-5"}`}
            aria-label="Параметры тестовой партии"
          >
            {!isV2 && (
              <label className="flex flex-col gap-1 text-xs text-muted">
                Лимит ходов
                <input
                  type="number"
                  min={1}
                  max={500}
                  value={turnLimit}
                  onChange={(e) => setTurnLimit(Math.max(1, Number(e.target.value) || 1))}
                  className="input px-2.5 py-1.5 text-sm text-ink"
                />
              </label>
            )}
            <label className="flex flex-col gap-1 text-xs text-muted">
              Сбор заявок (сек)
              <input
                type="number"
                min={1}
                max={3600}
                value={collectSec}
                onChange={(e) => setCollectSec(Math.max(1, Number(e.target.value) || 1))}
                className="input px-2.5 py-1.5 text-sm text-ink"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              Голосование (сек)
              <input
                type="number"
                min={1}
                max={3600}
                value={votingSec}
                onChange={(e) => setVotingSec(Math.max(1, Number(e.target.value) || 1))}
                className="input px-2.5 py-1.5 text-sm text-ink"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              Бросок (сек)
              <input
                type="number"
                min={1}
                max={3600}
                value={rollSec}
                onChange={(e) => setRollSec(Math.max(1, Number(e.target.value) || 1))}
                className="input px-2.5 py-1.5 text-sm text-ink"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              Мест игроков
              <input
                type="number"
                min={1}
                max={6}
                value={players}
                onChange={(e) => setPlayers(Math.min(6, Math.max(1, Number(e.target.value) || 1)))}
                className="input px-2.5 py-1.5 text-sm text-ink"
              />
            </label>
          </section>
          {launchError && (
            <p role="alert" className="text-sm text-bad">
              {launchError}
            </p>
          )}
          {isV2Document(activeDoc) ? (
            <AdventureGraphEditor
              document={activeDoc}
              onChange={(next) => {
                if (!save.isPending) save.reset();
                setEditedDoc(next);
              }}
            />
          ) : (
            <AdventureGraph document={activeDoc} />
          )}
        </>
      )}
    </main>
  );
}
