import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import AdventureGraph from "../author/adventure/AdventureGraph";
import AdventureGraphEditor from "../author/adventure/AdventureGraphEditor";
import {
  isV2Document,
  readAdventure,
  validateAdventureDocument,
  type AdventureDocument,
} from "../author/adventure/adventureDocument";
import BackButton from "../components/BackButton";
import Header from "../components/Header";
import { ApiError, api } from "../lib/api";
import type { PromotedAdventureProject } from "../lib/api.gen";
import { authorKeys } from "../lib/authoring";
import type { SchemaIssue } from "../lib/jsonCheck";
import { useAdventurePreview } from "../stores/adventurePreview";
import { useSession } from "../stores/session";

const draftsUrl = "/api/author/adventure-drafts";
type Draft = { id: string; revision: number; title: string; document: AdventureDocument };

function conflictRevisionOf(error: unknown): number | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const detail = (error.data as { detail?: { current_revision?: unknown } } | undefined)?.detail;
  return typeof detail?.current_revision === "number" ? detail.current_revision : null;
}

export default function AdventurePreviewPage() {
  const { draftId } = useParams<{ draftId?: string }>();
  const navigate = useNavigate();
  const client = useQueryClient();
  const authorId = useSession((s) => s.user?.id);
  const draftsKey = ["author", "adventure-drafts", authorId] as const;

  const {
    document,
    draft,
    stored,
    open,
    setDocument,
    setSaved,
    resetToStored,
  } = useAdventurePreview();

  const [editingJson, setEditingJson] = useState(false);
  const [jsonDraft, setJsonDraft] = useState("");
  const [jsonIssues, setJsonIssues] = useState<SchemaIssue[]>([]);
  const [justSaved, setJustSaved] = useState(false);

  const shouldFetchDraft = Boolean(draftId && (draft?.id !== draftId || !document));
  const draftQuery = useQuery({
    queryKey: ["author", "adventure-draft", draftId, authorId] as const,
    queryFn: () => api<Draft>(`${draftsUrl}/${draftId}`),
    enabled: shouldFetchDraft,
  });

  useEffect(() => {
    if (!draftId || !draftQuery.data) return;
    if (draft?.id === draftQuery.data.id && document) return;
    open({
      document: draftQuery.data.document,
      raw: JSON.stringify(draftQuery.data.document, null, 2),
      source: draftQuery.data.title,
      draft: { id: draftQuery.data.id, revision: draftQuery.data.revision },
      stored: draftQuery.data.document,
    });
  }, [draftId, draftQuery.data, draft?.id, document, open]);

  const restore = useMutation({
    mutationFn: (id: string) => api<Draft>(`${draftsUrl}/${id}`),
    onSuccess: (saved) => {
      open({
        document: saved.document,
        raw: JSON.stringify(saved.document, null, 2),
        source: saved.title,
        draft: { id: saved.id, revision: saved.revision },
        stored: saved.document,
      });
      setJsonIssues([]);
      setEditingJson(false);
      setJustSaved(false);
      save.reset();
      promote.reset();
      client.setQueryData(["author", "adventure-draft", saved.id, authorId], saved);
    },
  });

  const save = useMutation({
    mutationFn: ({ id, revision, value }: { id: string; revision: number; value: AdventureDocument }) =>
      api<Draft>(`${draftsUrl}/${id}`, {
        method: "PUT",
        body: { expected_revision: revision, document: value },
      }),
    onSuccess: (saved, { value }) => {
      setSaved({ id: saved.id, revision: saved.revision }, value);
      setJustSaved(true);
      client.setQueryData(["author", "adventure-draft", saved.id, authorId], saved);
      void client.invalidateQueries({ queryKey: draftsKey });
      if (!draftId) {
        navigate(`/author/adventure/${saved.id}`, { replace: true });
      }
    },
  });

  const promote = useMutation({
    mutationFn: ({ id, revision }: { id: string; revision: number }) =>
      api<PromotedAdventureProject>(`${draftsUrl}/${id}/project`, {
        body: { expected_revision: revision },
      }),
    onSuccess: ({ project_id }) => {
      void client.invalidateQueries({ queryKey: draftsKey });
      void client.invalidateQueries({ queryKey: authorKeys.projects });
      void client.invalidateQueries({ queryKey: ["worlds-catalog"] });
      navigate(`/author/${project_id}`);
    },
  });

  const activeDoc =
    draftId && draft?.id !== draftId ? (draftQuery.data?.document ?? null) : document;
  const isV2 = activeDoc ? isV2Document(activeDoc) : false;
  const documentIssues = activeDoc && isV2 ? validateAdventureDocument(activeDoc) : [];
  const conflictRevision = conflictRevisionOf(save.error);

  function handleJsonSubmit(e: React.FormEvent) {
    e.preventDefault();
    const result = readAdventure(jsonDraft);
    setJsonIssues(result.issues);
    if (!result.document) return;
    save.reset();
    promote.reset();
    setJustSaved(false);
    setDocument(result.document, jsonDraft);
    setEditingJson(false);
  }

  return (
    <>
      <Header>
        <BackButton fallback="/author?tab=adventure" />
      </Header>

      <main
        className={`mx-auto flex w-full flex-col gap-4 p-4 sm:p-6 ${
          isV2 ? "lg:px-8" : "max-w-4xl"
        }`}
      >
        {draftId && draftQuery.isPending && !activeDoc && (
          <p role="status" className="text-sm text-muted">
            Загружаем черновик…
          </p>
        )}

        {draftId && draftQuery.isError && !activeDoc && (
          <div role="alert" className="card flex flex-wrap items-center justify-between gap-3 p-4 text-sm text-bad">
            <span>Не удалось открыть черновик.</span>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => void draftQuery.refetch()}
                className="btn px-3 py-1.5 text-xs text-ink"
              >
                Повторить
              </button>
              <Link to="/author?tab=adventure" className="btn px-3 py-1.5 text-xs text-ink">
                К импорту JSON
              </Link>
            </div>
          </div>
        )}

        {!draftId && !activeDoc && (
          <section className="card grid gap-3 p-6 text-sm">
            <h1 className="font-heading text-xl text-ink">Предпросмотр сценария</h1>
            <p className="text-muted">
              Нет открытого сценария для предпросмотра. Импортируйте JSON или создайте новый сценарий на вкладке импорта.
            </p>
            <div>
              <Link to="/author?tab=adventure" className="btn btn-primary min-h-11 px-4">
                Перейти к импорту JSON
              </Link>
            </div>
          </section>
        )}

        {activeDoc && (
          <>
            <div className="card grid min-w-0 grid-cols-1 gap-3 p-4 sm:p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2 text-sm text-muted">
                  <Link to="/author?tab=adventure" className="btn min-h-10 px-3 text-xs">
                    ← Импорт JSON
                  </Link>
                  <p>
                    {draft?.revision
                      ? `Черновик · ревизия ${draft.revision}`
                      : `JSON v${activeDoc.schema_version} · Предпросмотр`}
                  </p>
                  {draft?.revision && stored !== activeDoc && (
                    <span className="rounded-md border border-accent/40 bg-accent/10 px-2 py-0.5 text-xs font-medium text-ink">
                      Есть изменения
                    </span>
                  )}
                  {isV2 && documentIssues.length > 0 && (
                    <span className="rounded-md border border-bad/40 bg-ember-bg px-2 py-0.5 text-xs font-medium text-bad">
                      Ошибок: {documentIssues.length}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={save.isPending || promote.isPending}
                    className={`btn min-h-11 px-4 ${editingJson ? "border-accent bg-accent/15" : ""}`}
                    onClick={() => {
                      if (!editingJson) {
                        setJsonDraft(JSON.stringify(activeDoc, null, 2));
                        setJsonIssues([]);
                      }
                      setEditingJson((v) => !v);
                    }}
                  >
                    {editingJson ? "Скрыть JSON" : "Изменить JSON"}
                  </button>
                  <a
                    download="adventure.json"
                    href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(activeDoc, null, 2))}`}
                    className="btn min-h-11 px-4"
                  >
                    Скачать JSON
                  </a>
                  {stored && stored !== activeDoc && (
                    <button
                      type="button"
                      disabled={save.isPending || promote.isPending}
                      className="btn min-h-11 px-4"
                      onClick={() => {
                        resetToStored();
                        setJustSaved(false);
                        save.reset();
                      }}
                    >
                      Отменить изменения
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={save.isPending || stored === activeDoc || documentIssues.length > 0}
                    title={
                      documentIssues.length > 0
                        ? "Сначала исправьте ошибки графа"
                        : stored === activeDoc
                          ? "Изменений нет"
                          : undefined
                    }
                    className="btn btn-primary min-h-11 px-4 disabled:opacity-50"
                    onClick={() => {
                      setJustSaved(false);
                      const target = draft ?? { id: crypto.randomUUID(), revision: 0 };
                      save.mutate({ ...target, value: activeDoc });
                    }}
                  >
                    {save.isPending
                      ? "Сохранение…"
                      : draft?.revision
                        ? "Сохранить изменения"
                        : "Сохранить черновик"}
                  </button>
                  {draft?.revision ? (
                    <button
                      type="button"
                      disabled={save.isPending || promote.isPending || stored !== activeDoc}
                      title={stored !== activeDoc ? "Сначала сохраните изменения черновика" : undefined}
                      className="btn btn-primary min-h-11 px-4 disabled:opacity-50"
                      onClick={() => promote.mutate(draft)}
                    >
                      {promote.isPending ? "Создаём проект…" : "Перевести в проект"}
                    </button>
                  ) : null}
                </div>
              </div>

              {save.error && (
                <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-bad">
                  <span>
                    {save.error instanceof ApiError ? save.error.message : "Не удалось сохранить черновик."}
                    {conflictRevision !== null ? ` (Уже сохранена ревизия ${conflictRevision})` : ""}
                  </span>
                  {conflictRevision !== null && draft?.id && (
                    <button
                      type="button"
                      onClick={() => restore.mutate(draft.id)}
                      className="btn px-3 py-1 text-xs text-ink"
                    >
                      Открыть ревизию {conflictRevision}
                    </button>
                  )}
                </div>
              )}

              {promote.error && (
                <p role="alert" className="text-sm text-bad">
                  {promote.error instanceof ApiError ? promote.error.message : "Не удалось создать проект."}
                </p>
              )}

              {justSaved && (
                <p role="status" className="text-sm text-ink-2">
                  Черновик сохранён.
                </p>
              )}
            </div>

            {editingJson && (
              <section className="card grid gap-3 p-4 sm:p-5" aria-label="Редактирование JSON">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label htmlFor="adventure-json-textarea" className="text-sm font-medium text-ink">
                    JSON приключения
                  </label>
                  <div className="flex flex-wrap gap-2 text-xs">
                    <button
                      type="button"
                      disabled={!jsonDraft.trim()}
                      onClick={() => {
                        try {
                          const parsed = JSON.parse(jsonDraft.replace(/^\uFEFF/, ""));
                          const formatted = JSON.stringify(parsed, null, 2);
                          setJsonDraft(formatted);
                          setJsonIssues(readAdventure(formatted).issues);
                        } catch {
                          setJsonIssues(readAdventure(jsonDraft).issues);
                        }
                      }}
                      className="btn px-2.5 py-1 text-xs"
                    >
                      Форматировать JSON
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingJson(false)}
                      className="btn px-2.5 py-1 text-xs"
                    >
                      Закрыть
                    </button>
                  </div>
                </div>
                <form onSubmit={handleJsonSubmit} className="grid gap-3">
                  <textarea
                    id="adventure-json-textarea"
                    value={jsonDraft}
                    onChange={(e) => {
                      setJsonDraft(e.target.value);
                      setJsonIssues([]);
                    }}
                    spellCheck={false}
                    rows={12}
                    className="rounded-xl border border-line bg-raised p-3 font-mono text-xs text-ink"
                  />
                  <div className="flex flex-wrap gap-2">
                    <button type="submit" disabled={!jsonDraft.trim()} className="btn btn-primary min-h-10 px-4 text-sm">
                      Проверить и открыть граф
                    </button>
                  </div>
                </form>
                {jsonIssues.length > 0 && (
                  <div role="alert" className="rounded-xl border border-bad/40 bg-ember-bg p-3 text-sm text-bad">
                    <p className="font-semibold">
                      Исправьте ошибки в JSON. Ниже открыт последний корректный сценарий.
                    </p>
                    <ul className="mt-2 list-inside list-disc space-y-1 break-words">
                      {jsonIssues.map(({ path, message }, i) => (
                        <li key={i}>
                          <code>{path}</code> — {message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>
            )}

            {isV2Document(activeDoc) ? (
              <AdventureGraphEditor
                document={activeDoc}
                preview
                onChange={(next) => {
                  setJustSaved(false);
                  if (!save.isPending) save.reset();
                  setDocument(next);
                }}
              />
            ) : (
              <AdventureGraph key={activeDoc.adventure.title} document={activeDoc} />
            )}
          </>
        )}
      </main>
    </>
  );
}
