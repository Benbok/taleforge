import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import AdventureImport from "../author/adventure/AdventureImport";
import DeleteProjectButton from "../author/DeleteProjectButton";
import BackButton from "../components/BackButton";
import Header from "../components/Header";
import { authoring, authorKeys } from "../lib/authoring";

export default function AuthorProjectsPage() {
  const [params, setParams] = useSearchParams();
  const requestedTab = params.get("tab");
  const tab = requestedTab === "adventure" || requestedTab === "import" ? "adventure" : "projects";
  const projects = useQuery({
    queryKey: authorKeys.projects,
    queryFn: authoring.listProjects,
    enabled: tab === "projects",
  });

  return (
    <>
      <Header>
        <BackButton fallback="/?tab=worlds" />
      </Header>
      <main className="mx-auto flex max-w-4xl flex-col gap-8 p-4 sm:p-6">
        <header className="flex flex-col gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-accent">
            <span>Мастерская TaleForge</span>
            <span>•</span>
            <span>Story Studio</span>
          </div>
          <h1 className="font-heading text-3xl font-bold tracking-tight text-ink">Творческая студия</h1>
          <p className="max-w-2xl text-sm leading-relaxed text-ink-2">
            Импортируйте и редактируйте приключения в формате JSON v2, обсуждайте узлы с ассистентом и запускайте тестовые партии.
          </p>
        </header>

        <nav role="tablist" aria-label="Разделы пространства автора" className="flex flex-wrap gap-2 border-b border-line pb-3">
          {([["projects", "Мои проекты"], ["adventure", "Импорт JSON"]] as const).map(([id, label]) => (
            <button
              key={id}
              id={`author-tab-${id}`}
              type="button"
              role="tab"
              aria-selected={tab === id}
              aria-controls={`author-panel-${id}`}
              className={`btn min-h-11 px-4 ${tab === id ? "btn-primary" : "bg-surface text-ink-2"}`}
              onClick={() =>
                setParams((previous) => {
                  const next = new URLSearchParams(previous);
                  next.set("tab", id);
                  return next;
                })
              }
            >
              {label}
            </button>
          ))}
        </nav>

        <div role="tabpanel" id={`author-panel-${tab}`} aria-labelledby={`author-tab-${tab}`} className="flex flex-col gap-8">
          {tab === "adventure" ? (
            <AdventureImport />
          ) : (
            <section aria-labelledby="projects-heading" className="flex flex-col gap-3">
              <div className="flex items-center justify-between">
                <h2 id="projects-heading" className="font-heading text-lg text-ink">Ваши проекты</h2>
                {projects.data && (
                  <span className="text-xs text-muted">Всего: {projects.data.length}</span>
                )}
              </div>

              <ul className="grid gap-3 sm:grid-cols-2" aria-label="Проекты">
                {(projects.data ?? []).map((p) => (
                  <li
                    key={p.id}
                    className="group flex flex-col rounded-xl border border-line bg-surface transition-all hover:border-accent/60 hover:bg-raised hover:shadow-md"
                  >
                    <Link
                      className="flex min-h-24 flex-1 flex-col justify-between p-4"
                      to={`/author/${p.id}`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <span className="font-heading text-base font-medium text-ink transition-colors group-hover:text-accent">
                          {p.title}
                        </span>
                        <span className="rounded bg-line-soft px-2 py-0.5 text-xs text-muted">
                          JSON v2 · рев. {p.draft_revision}
                        </span>
                        {p.listed === false && (
                          <span className="rounded border border-line px-2 py-0.5 text-xs text-muted">Скрыт из каталога</span>
                        )}
                      </div>
                      <div className="mt-4 flex items-center justify-between text-xs text-muted">
                        <span>Открыть редактор v2</span>
                        <span className="transition-transform group-hover:translate-x-1">→</span>
                      </div>
                    </Link>
                    <div className="flex justify-end border-t border-line px-4 py-2">
                      <DeleteProjectButton
                        projectId={p.id}
                        title={p.title}
                        className="px-2.5 py-1 text-xs"
                      />
                    </div>
                  </li>
                ))}
                {projects.data?.length === 0 && (
                  <li className="col-span-full rounded-xl border border-dashed border-line bg-surface/50 p-8 text-center">
                    <p className="font-heading text-base text-ink">У вас пока нет проектов JSON v2</p>
                    <p className="mt-1 text-sm text-muted">
                      Откройте вкладку{" "}
                      <Link className="text-accent underline" to="/author?tab=adventure">
                        «Импорт JSON»
                      </Link>
                      , чтобы загрузить приключение или создать новый сценарий.
                    </p>
                  </li>
                )}
              </ul>
            </section>
          )}
        </div>
      </main>
    </>
  );
}
