import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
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
import example from "./adventure-v1.example.json?url";
import exampleText from "./adventure-v1.example.json?raw";
import exampleV2 from "./adventure-v2.example.json?url";
import exampleV2Text from "./adventure-v2.example.json?raw";
import schema from "virtual:adventure-schema";
import schemaV2 from "virtual:adventure-schema-v2";

const draftsUrl = "/api/author/adventure-drafts";
const schemaDownload = `data:application/schema+json;charset=utf-8,${encodeURIComponent(JSON.stringify(schema, null, 2))}`;
const schemaV2Download = `data:application/schema+json;charset=utf-8,${encodeURIComponent(JSON.stringify(schemaV2, null, 2))}`;
type DraftSummary = { id: string; revision: number; title: string };

export default function AdventureImport() {
  const [raw, setRaw] = useState("");
  const [source, setSource] = useState("");
  const [reading, setReading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [checked, setChecked] = useState(false);
  const [issues, setIssues] = useState<SchemaIssue[]>([]);
  const navigate = useNavigate();
  const authorId = useSession((state) => state.user?.id);
  const draftsKey = ["author", "adventure-drafts", authorId] as const;
  const inputRevision = useRef(0);
  const openPreview = useAdventurePreview((s) => s.open);
  const currentPreviewDraftId = useAdventurePreview((s) => s.draft?.id ?? null);
  const clearPreview = useAdventurePreview((s) => s.clear);

  const drafts = useQuery({
    queryKey: draftsKey,
    queryFn: () => api<DraftSummary[]>(draftsUrl),
  });

  function validate(value: string): AdventureDocument | null {
    const result = readAdventure(value);
    setIssues(result.issues);
    setChecked(Boolean(result.document));
    return result.document;
  }

  function openInPreviewPage(value: string, label = source) {
    inputRevision.current++;
    setReading(false);
    const next = validate(value);
    if (!next) return;
    openPreview({
      document: next,
      raw: value,
      source: label,
      draft: null,
      stored: null,
    });
    navigate("/author/adventure/preview");
  }

  async function loadFile(file: File) {
    const revision = ++inputRevision.current;
    setSource(file.name);
    setRaw("");
    setChecked(false);
    setIssues([]);
    setReading(true);
    try {
      const value = await file.text();
      if (revision !== inputRevision.current) return;
      setRaw(value);
      validate(value);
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
        <p className="mt-1 text-sm text-muted">
          Откройте пример, начните сценарий с нуля или вставьте JSON (v1 / v2). Предпросмотр и редактор графа откроются на отдельной странице.
        </p>

        <div className="my-4 space-y-2.5">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <button
              type="button"
              className="btn btn-primary min-h-11 px-4"
              onClick={() => openInPreviewPage(exampleV2Text, "Колокол Стеклянной бухты · пример v2")}
            >
              Открыть пример v2
            </button>
            <button
              type="button"
              className="btn min-h-11 px-4"
              onClick={() => {
                const starter = createEmptyAdventureV2();
                const formatted = JSON.stringify(starter, null, 2);
                openPreview({
                  document: starter,
                  raw: formatted,
                  source: "Новый сценарий v2",
                  draft: null,
                  stored: null,
                });
                navigate("/author/adventure/preview");
              }}
            >
              Создать пустой сценарий
            </button>
            <button
              type="button"
              className="btn min-h-11 px-4"
              onClick={() => openInPreviewPage(exampleText, "Склеп Давоса · пример")}
            >
              Открыть пример
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
            <span>Файлы схем и образцов:</span>
            <a href={schemaV2Download} download="adventure-v2.schema.json" className="text-accent underline">
              Скачать схему v2
            </a>
            <a href={exampleV2} download="adventure-v2.example.json" className="text-accent underline">
              Скачать пример v2
            </a>
            <a href={schemaDownload} download="adventure-v1.schema.json" className="text-accent underline">
              Скачать схему v1
            </a>
            <a href={example} download="adventure-v1.example.json" className="text-accent underline">
              Скачать пример
            </a>
          </div>
        </div>

        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            openInPreviewPage(raw);
          }}
        >
          <div
            className={`rounded-xl border-2 border-dashed p-4 ${dragging ? "border-accent bg-accent/10" : "border-line bg-raised"}`}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={(event) => {
              if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) {
                setDragging(false);
              }
            }}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              const file = event.dataTransfer.files.item(0);
              if (file) void loadFile(file);
            }}
          >
            <label className="grid gap-2 text-sm font-medium text-ink">
              Файл приключения
              <input
                type="file"
                accept=".json,application/json"
                className="max-w-full text-sm text-muted file:mr-3 file:rounded-lg file:border-0 file:bg-surface file:px-3 file:py-2 file:text-ink"
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0];
                  if (file) void loadFile(file);
                  event.currentTarget.value = "";
                }}
              />
            </label>
            <p className="mt-2 text-xs text-muted">Файл также можно перетащить сюда.</p>
            {source && (
              <p role="status" className="mt-2 break-all text-sm text-ink-2">
                {source}
                {reading ? " · Читаем файл…" : checked ? " · Проверка пройдена" : ""}
              </p>
            )}
          </div>

          <div className="grid gap-2 text-sm text-ink">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="adventure-json-textarea" className="font-medium text-ink">
                JSON приключения
              </label>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <button
                  type="button"
                  disabled={!raw.trim() || reading}
                  onClick={() => {
                    try {
                      const parsed = JSON.parse(raw.replace(/^\uFEFF/, ""));
                      const formatted = JSON.stringify(parsed, null, 2);
                      setRaw(formatted);
                      validate(formatted);
                    } catch {
                      validate(raw);
                    }
                  }}
                  className="btn px-2.5 py-1 text-xs"
                >
                  Форматировать JSON
                </button>
                {raw.trim().length > 0 && (
                  <button
                    type="button"
                    disabled={reading}
                    onClick={() => {
                      inputRevision.current++;
                      setRaw("");
                      setSource("");
                      setChecked(false);
                      setIssues([]);
                    }}
                    className="btn px-2.5 py-1 text-xs text-muted"
                  >
                    Очистить
                  </button>
                )}
              </div>
            </div>
            <textarea
              id="adventure-json-textarea"
              value={raw}
              onChange={(event) => {
                inputRevision.current++;
                setRaw(event.target.value);
                setSource("");
                setReading(false);
                setChecked(false);
                setIssues([]);
              }}
              spellCheck={false}
              rows={9}
              className="rounded-xl border border-line bg-raised p-3 font-mono text-xs text-ink"
            />
          </div>

          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={reading || !raw.trim()} className="btn btn-primary min-h-11 px-4">
              Проверить и открыть граф
            </button>
          </div>
        </form>

        {issues.length > 0 && (
          <div role="alert" className="mt-4 rounded-xl border border-bad/40 bg-ember-bg p-3 text-sm text-bad">
            <p className="font-semibold">Исправьте ошибки в JSON.</p>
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
