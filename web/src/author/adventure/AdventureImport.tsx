import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../../lib/api";
import type { SchemaIssue } from "../../lib/jsonCheck";
import { useAdventurePreview } from "../../stores/adventurePreview";
import { useSession } from "../../stores/session";
import {
  readAdventure,
  type AdventureDocument,
} from "./adventureDocument";
import { createEmptyAdventureV2 } from "./adventureGraphHelpers";

const draftsUrl = "/api/author/adventure-drafts";
type DraftSummary = { id: string; revision: number; title: string };

export default function AdventureImport() {
  const [reading, setReading] = useState(false);
  const [issues, setIssues] = useState<SchemaIssue[]>([]);
  const navigate = useNavigate();
  const authorId = useSession((state) => state.user?.id);
  const draftsKey = ["author", "adventure-drafts", authorId] as const;
  const fileInput = useRef<HTMLInputElement>(null);
  const inputRevision = useRef(0);
  const openPreview = useAdventurePreview((s) => s.open);
  const currentPreviewDraftId = useAdventurePreview((s) => s.draft?.id ?? null);
  const clearPreview = useAdventurePreview((s) => s.clear);

  const drafts = useQuery({
    queryKey: draftsKey,
    queryFn: () => api<DraftSummary[]>(draftsUrl),
  });

  useEffect(() => () => { inputRevision.current++; }, []);

  function openInPreviewPage(document: AdventureDocument, raw: string, source: string) {
    inputRevision.current++;
    setReading(false);
    openPreview({ document, raw, source, draft: null, stored: null });
    navigate("/author/adventure/preview");
  }

  async function loadFile(file: File) {
    const revision = ++inputRevision.current;
    setIssues([]);
    setReading(true);
    try {
      const raw = await file.text();
      if (revision !== inputRevision.current) return;
      const result = readAdventure(raw);
      if (result.document) {
        openInPreviewPage(result.document, raw, file.name);
      } else {
        setIssues(result.issues);
      }
    } catch {
      if (revision === inputRevision.current) {
        setIssues([{ path: file.name, message: "Не удалось прочитать файл" }]);
      }
    } finally {
      if (revision === inputRevision.current) setReading(false);
    }
  }

  return (
    <>
      {(drafts.isError || !!drafts.data?.length) && (
        <section
          className="grid gap-3 rounded-2xl border border-line bg-surface p-4 sm:p-6"
          aria-labelledby="adventure-drafts-heading"
        >
          <h2 id="adventure-drafts-heading" className="font-heading text-xl text-ink">
            Черновики приключений
          </h2>
          {drafts.isError && (
            <button
              type="button"
              onClick={() => void drafts.refetch()}
              className="btn justify-self-start px-4 py-2"
            >
              Повторить загрузку черновиков
            </button>
          )}
          {!!drafts.data?.length && (
            <ul className="grid gap-2 sm:grid-cols-2">
              {drafts.data.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    disabled={reading}
                    onClick={() => {
                      if (currentPreviewDraftId !== item.id) {
                        clearPreview();
                      }
                      navigate(`/author/adventure/${item.id}`);
                    }}
                    className="flex w-full items-center justify-between gap-3 rounded-xl border border-line bg-raised p-3 text-left text-ink hover:border-accent"
                  >
                    <span className="min-w-0 break-words">{item.title}</span>
                    <span className="shrink-0 text-xs text-muted">Ревизия {item.revision}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <section
        className="scroll-mt-24 rounded-2xl border border-line bg-surface p-4 sm:p-6"
        aria-labelledby="adventure-import-heading"
      >
        <h2 id="adventure-import-heading" className="font-heading text-xl text-ink">
          Приключение из JSON
        </h2>
        <div className="mt-4 flex flex-wrap gap-2 text-sm">
          <input
            ref={fileInput}
            type="file"
            accept=".json,application/json"
            aria-label="Файл приключения"
            hidden
            onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (file) void loadFile(file);
            }}
          />
          <button
            type="button"
            className="btn btn-primary min-h-11 px-4"
            disabled={reading}
            onClick={() => fileInput.current?.click()}
          >
            {reading ? "Читаем файл…" : "Выбрать файл"}
          </button>
          <button
            type="button"
            className="btn min-h-11 px-4"
            onClick={() => {
              const starter = createEmptyAdventureV2();
              openInPreviewPage(starter, JSON.stringify(starter, null, 2), "Новый сценарий v2");
            }}
          >
            Создать пустой сценарий
          </button>
        </div>

        {issues.length > 0 && (
          <div role="alert" className="mt-4 rounded-xl border border-bad/40 bg-ember-bg p-3 text-sm text-bad">
            <p className="font-semibold">Не удалось открыть файл приключения.</p>
            <ul className="mt-2 list-inside list-disc space-y-1 break-words">
              {issues.map(({ path, message }, i) => (
                <li key={i}>
                  <code>{path}</code> — {message}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    </>
  );
}
