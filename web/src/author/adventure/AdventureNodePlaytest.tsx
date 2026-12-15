import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";

import { api, ApiError } from "../../lib/api";
import type { NodePlaytestStart, NodePlaytestTurn, PlaytestView } from "../../lib/api.gen";
import type { AdventureDocumentV2, StoryNodeV2 } from "./adventureDocument";
import { sameDocument } from "./unsavedBackup";

const DECISIONS = {
  intro: "Завязка", clarification: "Ответ без перехода", impossible: "Действие недоступно",
  obvious: "Действие без броска", check: "Проверка",
};

type Exchange = { player?: string; view: PlaytestView };
type Run = { document: AdventureDocumentV2; exchanges: Exchange[] };

export function useAdventureNodePlaytest(projectId: string, document: AdventureDocumentV2 | null) {
  const [visible, setVisible] = useState(false);
  const [run, setRun] = useState<Run | null>(null);
  const [text, setText] = useState("");
  const url = `/api/author/projects/${encodeURIComponent(projectId)}/node-playtests`;
  const startRequest = useMutation({
    mutationFn: ({ document, nodeId }: { document: AdventureDocumentV2; nodeId: string }) =>
      api<PlaytestView>(url, { body: { document, node_id: nodeId } satisfies NodePlaytestStart }),
    onSuccess: (view, args) => {
      setRun({ document: args.document, exchanges: [{ view }] });
      setText("");
    },
  });
  const turnRequest = useMutation({
    mutationFn: ({ view, text }: { view: PlaytestView; text: string }) => api<PlaytestView>(
      `${url}/${encodeURIComponent(view.id)}/turns`, { body: { text, step: view.step } satisfies NodePlaytestTurn },
    ),
    onSuccess: (view, args) => {
      setRun((current) => current && { ...current, exchanges: [...current.exchanges, { player: args.text, view }] });
      setText("");
    },
  });
  const busy = startRequest.isPending || turnRequest.isPending;
  const latest = run?.exchanges.at(-1)?.view;
  const snapshot = run?.document;
  const changed = useMemo(() => Boolean(snapshot && snapshot !== document && !sameDocument(snapshot, document)),
    [snapshot, document]);
  function start(node: StoryNodeV2) {
    if (!document || busy) return;
    turnRequest.reset();
    setVisible(true);
    startRequest.mutate({ document, nodeId: node.id });
  }
  function close() {
    setVisible(false);
    setRun(null);
    setText("");
    turnRequest.reset();
    startRequest.reset();
  }
  const error = startRequest.error ?? turnRequest.error;
  const expired = turnRequest.error instanceof ApiError && turnRequest.error.status === 404;
  return {
    start,
    busy,
    panel: visible ? <NodePlaytestPanel
      exchanges={run?.exchanges ?? []}
      latest={latest}
      changed={changed}
      text={text}
      setText={setText}
      busy={busy}
      status={startRequest.isPending ? "Запускаем симуляцию…" : turnRequest.isPending ? "Мастер обрабатывает ход…" : null}
      error={error ? error instanceof ApiError ? error.message : "Ошибка симуляции. Попробуйте ещё раз." : null}
      expired={expired}
      close={close}
      onSend={() => {
        if (latest && !latest.finished && text.trim() && !busy && !expired) {
          startRequest.reset();
          turnRequest.mutate({ view: latest, text: text.trim() });
        }
      }}
    /> : null,
  };
}

function NodePlaytestPanel({ exchanges, latest, changed, text, setText, busy, status, error, expired, close, onSend }: {
  exchanges: Exchange[];
  latest?: PlaytestView;
  changed: boolean;
  text: string;
  setText: (text: string) => void;
  busy: boolean;
  status: string | null;
  error: string | null;
  expired: boolean;
  close: () => void;
  onSend: () => void;
}) {
  const panelRef = useRef<HTMLElement>(null);
  const journalRef = useRef<HTMLDivElement>(null);
  const name = useId();
  useEffect(() => { panelRef.current?.focus(); }, []);
  useEffect(() => {
    const journal = journalRef.current;
    if (journal) journal.scrollTop = journal.scrollHeight;
  }, [exchanges]);
  const inputLabel = latest?.node_kind === "opening" ? "Название отряда" : "Действие или реплика";
  return (
    <section ref={panelRef} tabIndex={-1} aria-labelledby={name} className="grid min-w-0 gap-3 rounded-xl border border-accent/50 bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 id={name} className="font-heading text-lg text-ink">Симуляция с мастером</h3>
          {latest && <p className="text-sm text-ink-2">Сейчас: {latest.node_title} · ход {latest.turn_number}</p>}
        </div>
        <button type="button" className="btn px-2.5 py-1 text-xs" onClick={close} disabled={busy}>Закрыть симуляцию</button>
      </div>
      <p className="text-xs text-muted">
        Один герой, без голосования и таймеров. Броски автоматические. Эффекты предыдущих сцен не применяются.
        Симуляция не создаёт партию и не сохраняет ревизию.
      </p>
      {changed && <p role="status" className="text-xs text-muted">Граф изменился. Для проверки новых правок снова нажмите «Тестировать узел».</p>}
      {exchanges.length > 0 && (
        <div ref={journalRef} role="log" aria-label="Журнал симуляции" className="grid max-h-96 gap-3 overflow-auto overscroll-contain rounded-lg bg-raised p-3 text-sm">
          {exchanges.map(({ player, view }) => (
            <div key={view.step} className="grid gap-1.5 break-words">
              {player && <p className="whitespace-pre-wrap font-medium text-accent">Вы: {player}</p>}
              {view.roll && <p className="text-xs text-muted">Бросок {view.roll.trait}: d20 = {view.roll.natural}; итог {view.roll.total}, сложность {view.roll.difficulty} — {view.roll.success ? "успех" : "провал"}.</p>}
              {view.blocks.map((block, index) => (
                <p key={index} className="whitespace-pre-wrap text-ink-2">
                  {block.speaker && <strong>{block.speaker}: </strong>}{block.text}
                </p>
              ))}
              {view.transition ? (
                <p className="text-xs text-accent">
                  Переход: {view.transition.from_title} → {view.transition.to_title} ({view.transition.id}
                  {view.transition.approach_id ? ` · ${view.transition.approach_id}` : ""}
                  {view.transition.outcome ? ` · ${view.transition.outcome === "success" ? "успех" : "провал"}` : ""})
                </p>
              ) : view.decision && <p className="text-xs text-muted">{DECISIONS[view.decision]}</p>}
            </div>
          ))}
        </div>
      )}
      {status && <p role="status" className="text-sm text-muted">{status}</p>}
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
      {latest?.finished ? <p role="status" className="text-sm text-muted">Достигнут финал. Выберите узел и запустите новую симуляцию.</p> : latest && !expired && (
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); onSend(); }}>
          <label className="grid min-w-0 flex-1 gap-1 text-xs text-muted">
            {inputLabel}
            <textarea className="field min-w-0 p-2 text-sm" rows={2} maxLength={2000} value={text}
              onChange={(event) => setText(event.target.value)} disabled={busy} />
          </label>
          <button type="submit" className="btn btn-primary px-3 py-2 text-sm" disabled={busy || !text.trim()}>Отправить</button>
        </form>
      )}
    </section>
  );
}
