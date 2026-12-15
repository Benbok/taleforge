import { useId, useRef, useState } from "react";
import type { GraphEditDelta, GraphEditPreview, GraphEditQuestion } from "../../lib/api.gen";
import type { ManualDecision } from "./graphEditDecisions";

const GROUPS = [
  ["author", "Ваша правка"],
  ["links", "Изменения связей"],
  ["total", "Общий итог"],
] as const;

function targetLabel(target: Extract<ManualDecision, { kind: "add_transition" }>["target"]): string {
  return target.kind === "existing"
    ? target.node_id
    : `${target.node_id} (новый финал)`;
}

function decisionSummary(decision: ManualDecision): string {
  switch (decision.kind) {
    case "add_transition":
      return `Добавить переход ${decision.transition_id} → ${targetLabel(decision.target)}`;
    case "rebind_transition":
      return `Переназначить переход: способ ${decision.approach_id}, исход ${decision.outcome} → ${targetLabel(decision.target)}`;
    case "remove_transition":
      return (
        `Удалить переход ${decision.expected.from_node_id} → ${decision.expected.to_node_id}` +
        (decision.expected.trigger.kind === "approach"
          ? ` (${decision.expected.trigger.approach_id}/${decision.expected.trigger.outcome})`
          : " (ready)")
      );
    case "rebind_clue_source":
      return (
        `Переназначить источник улики: способ ${decision.approach_id}, исход ${decision.outcome}` +
        (decision.allow_add_effect ? ", добавить эффект раскрытия" : "")
      );
    case "rebind_route_step":
      return `Переназначить шаг маршрута: способ ${decision.approach_id}`;
  }
}

function Delta({ row }: { row: GraphEditDelta }) {
  const label = { added: "Добавлено", removed: "Удалено", changed: "Изменено" }[row.kind];
  const deletion = row.after === null || row.kind === "removed";
  return (
    <li className="min-w-0 border-t border-border/60 py-2 text-xs">
      <span className="break-all">{label}: <code>{row.path}</code></span>
      {deletion && (
        <p className="text-[11px] text-ink-2">Последствие удаления: запись будет удалена из документа.</p>
      )}
      <div className="grid min-w-0 gap-2 sm:grid-cols-2">
        {row.kind !== "added" && (
          <div className="min-w-0"><span>Было</span>
            <pre className="whitespace-pre-wrap break-all">{JSON.stringify(row.before, null, 2)}</pre>
          </div>
        )}
        {row.kind !== "removed" && (
          <div className="min-w-0"><span>Стало</span>
            <pre className="whitespace-pre-wrap break-all">{JSON.stringify(row.after, null, 2)}</pre>
          </div>
        )}
      </div>
    </li>
  );
}

/** Render the server's actual comparison. The owner supplies a synchronous freshness check. */
export default function GraphEditProposal({
  preview,
  blockedReason,
  decisions,
  questions,
  onApply,
  onCancel,
}: {
  preview: GraphEditPreview;
  blockedReason?: string;
  decisions?: ManualDecision[];
  questions?: GraphEditQuestion[];
  onApply: () => boolean;
  onCancel: () => void;
}) {
  const headingId = useId();
  const reasonId = useId();
  const detailsId = useId();
  const consumed = useRef(false);
  const [applied, setApplied] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const reason = applied ? "Изменения уже применены." : blockedReason;

  function apply() {
    if (reason || consumed.current) return;
    consumed.current = true;
    let success = false;
    try {
      success = onApply();
      setApplied(success);
    } finally {
      // A successful apply leaves this instance locked, even before a parent update.
      if (!success) consumed.current = false;
    }
  }

  return (
    <section aria-labelledby={headingId} className="min-w-0 max-w-full space-y-2 rounded border border-border p-3">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <h3 id={headingId} className="min-w-0 break-words font-semibold">Предпросмотр правки графа</h3>
        <button
          type="button"
          aria-expanded={!collapsed}
          aria-controls={detailsId}
          onClick={() => setCollapsed((prev) => !prev)}
          className="btn px-2.5 py-1 text-xs"
        >
          {collapsed ? "Развернуть предпросмотр" : "Свернуть предпросмотр"}
        </button>
      </div>
      <div id={detailsId} hidden={collapsed} className={collapsed ? "hidden" : "min-w-0 space-y-2"}>
      {GROUPS.map(([key, title]) => (
        <details key={key} open={key === "links"} className="min-w-0">
          <summary className="cursor-pointer break-words">{title}<span aria-hidden="true"> ({preview[key].length})</span></summary>
          {preview[key].length ? (
            <ul className="max-h-72 overflow-y-auto pr-1">{preview[key].map((row, index) => <Delta row={row} key={`${row.path}:${index}`} />)}</ul>
          ) : <p className="text-xs">Нет изменений</p>}
        </details>
      ))}
      {decisions && decisions.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold">Решения</h4>
          <ul className="max-h-48 space-y-0.5 overflow-y-auto pr-1 text-xs">
            {decisions.map((decision) => (
              <li key={decision.conflict_key} className="break-words">{decisionSummary(decision)}</li>
            ))}
          </ul>
        </section>
      )}
      {questions && questions.length > 0 && (
        <section className="min-w-0 space-y-1">
          <h4 className="text-xs font-semibold">Вопросы</h4>
          <ul className="max-h-48 space-y-0.5 overflow-y-auto pr-1 text-xs">
            {questions.map((question) => (
              <li key={question.key} className="break-words">{question.message}</li>
            ))}
          </ul>
        </section>
      )}
      </div>
      {reason && <p id={reasonId} role="status" className="min-w-0 break-words text-xs">{reason}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="button" aria-disabled={Boolean(reason)} aria-describedby={reason ? reasonId : undefined}
          title={reason} onClick={apply}>Применить всё</button>
        <button type="button" onClick={onCancel}>Закрыть предпросмотр</button>
      </div>
    </section>
  );
}
