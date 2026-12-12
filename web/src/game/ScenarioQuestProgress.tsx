import type { QuestEvidence, QuestProgress } from "../lib/api.gen";

const EVIDENCE_LABELS: Record<QuestEvidence["kind"], string> = {
  clue: "Улика",
  item: "Предмет",
  passage: "Доступ",
  npc: "Персонаж",
};

export default function ScenarioQuestProgress({ progress }: { progress: QuestProgress }) {
  const completed = progress.tasks.filter((task) => task.completed).length;

  return (
    <section className="card space-y-3 p-3.5" aria-label="Ход квеста">
      <header className="space-y-1">
        <p className="font-mono text-[11px] uppercase tracking-wider text-patina">Основной квест</p>
        <h2 className="font-heading text-base font-bold text-ink">{progress.title}</h2>
        <p className="text-xs font-medium text-ink-2" aria-live="polite">
          {progress.active_task_number == null ? "Квест завершён" : `Этап ${progress.active_task_number} из ${progress.total_tasks}`}
        </p>
        {progress.total_tasks > 1 && (
          <progress
            className="block h-1.5 w-full accent-accent"
            value={completed}
            max={progress.total_tasks}
            aria-label="Выполнено задач основного квеста"
          />
        )}
      </header>

      <ol className="space-y-2">
        {progress.tasks.map((task) => (
          <li key={task.id} aria-current={task.completed ? undefined : "step"}
            className={`space-y-2 rounded-xl border p-2.5 ${task.completed ? "border-line" : "border-accent/30 bg-accent/5"}`}>
            <div className="space-y-0.5">
              <p className="text-[11px] font-semibold text-patina">{task.completed ? "Выполнено" : "Текущая задача"}</p>
              <h3 className="text-sm font-semibold leading-snug text-ink">{task.title}</h3>
            </div>
            {task.evidence.length > 0 && (
              <ul className="space-y-2 border-t border-line pt-2">
                {task.evidence.map((entry) => (
                  <li key={`${entry.kind}:${entry.id}`} className="space-y-0.5 text-xs leading-snug">
                    <p className="text-[11px] text-muted">{EVIDENCE_LABELS[entry.kind]}</p>
                    <p className="font-semibold text-ink">{entry.title}</p>
                    <p className="text-ink-2">{entry.description}</p>
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}
