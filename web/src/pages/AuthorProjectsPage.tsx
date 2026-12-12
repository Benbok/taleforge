import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import ImportedAdventures from "../author/ImportedAdventures";
import AdventureImport from "../author/adventure/AdventureImport";
import BackButton from "../components/BackButton";
import Header from "../components/Header";
import { ApiError } from "../lib/api";
import { authoring, authorKeys, emptyStudio, mergeDraft } from "../lib/authoring";

export default function AuthorProjectsPage() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const requestedTab = params.get("tab");
  const tab = requestedTab === "import" || requestedTab === "adventure" ? requestedTab : "projects";
  const client = useQueryClient();
  const [title, setTitle] = useState("");
  const [premise, setPremise] = useState("");
  const [idea, setIdea] = useState("");
  const projects = useQuery({ queryKey: authorKeys.projects, queryFn: authoring.listProjects, enabled: tab === "projects" });

  const create = useMutation({
    mutationFn: async () => {
      const fields = { ...emptyStudio(title.trim()), premise };
      const project = await authoring.createProject({ title: title.trim(), studio: fields });
      const text = idea.trim();
      if (!text) return { project, idea: "" };
      try {
        // The idea becomes a first draft of the empty fields; the author's own text is never replaced.
        const proposal = await authoring.draftStudio(project.id, text);
        await authoring.saveStudio(project.id, project.draft_revision, mergeDraft(fields, proposal));
        return { project, idea: "" };
      } catch {
        return { project, idea: text }; // the project exists: the studio offers the same idea again
      }
    },
    onSuccess: ({ project, idea: retry }) => {
      void client.invalidateQueries({ queryKey: authorKeys.projects });
      navigate(`/author/${project.id}`, { state: retry ? { idea: retry } : undefined });
    },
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
            Создавайте собственные миры для ролевых приключений.
            Опишите законы и начало мира, обсудите их с мастером и сохраните версию для игры.
          </p>
        </header>

        <nav role="tablist" aria-label="Разделы пространства автора" className="flex flex-wrap gap-2 border-b border-line pb-3">
          {([["projects", "Мои проекты"], ["import", "Импорт кампаний"], ["adventure", "Импорт JSON"]] as const).map(([id, label]) => (
            <button key={id} id={`author-tab-${id}`} type="button" role="tab"
              aria-selected={tab === id} aria-controls={`author-panel-${id}`}
              className={`btn min-h-11 px-4 ${tab === id ? "btn-primary" : "bg-surface text-ink-2"}`}
              onClick={() => setParams((previous) => { const next = new URLSearchParams(previous); next.set("tab", id); return next; })}>
              {label}
            </button>
          ))}
        </nav>
        <div role="tabpanel" id={`author-panel-${tab}`} aria-labelledby={`author-tab-${tab}`} className="flex flex-col gap-8">
          {tab === "import" ? (
            <ImportedAdventures />
          ) : tab === "adventure" ? (
            <AdventureImport />
          ) : (
            <>
              <section aria-labelledby="projects-heading" className="flex flex-col gap-3">
                <div className="flex items-center justify-between">
                  <h2 id="projects-heading" className="font-heading text-lg text-ink">Ваши проекты</h2>
                  {projects.data && (
                    <span className="text-xs text-muted">Всего: {projects.data.length}</span>
                  )}
                </div>

                <ul className="grid gap-3 sm:grid-cols-2" aria-label="Проекты">
                  {(projects.data ?? []).map((p) => (
                    <li key={p.id}>
                      <Link
                        className="group flex min-h-24 flex-col justify-between rounded-xl border border-line bg-surface p-4 transition-all hover:border-accent/60 hover:bg-raised hover:shadow-md"
                        to={`/author/${p.id}`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <span className="font-heading text-base font-medium text-ink transition-colors group-hover:text-accent">
                            {p.title}
                          </span>
                          <span
                            className={`rounded px-2 py-0.5 text-xs ${
                              p.status === "published" ? "bg-patina text-on-accent" : p.status === "changed" ? "border border-warn/50 text-warn" : "bg-line-soft text-muted"
                            }`}
                          >
                            {p.imported_adventure ? "Приключение из JSON" : p.status === "published" ? `Опубликовано · v${p.latest_version}` : p.status === "changed" ? `Изменено после v${p.latest_version}` : "Черновик"}
                          </span>
                          {p.latest_version != null && p.listed === false && (
                            <span className="rounded border border-line px-2 py-0.5 text-xs text-muted">Скрыт из каталога</span>
                          )}
                        </div>
                        <div className="mt-4 flex items-center justify-between text-xs text-muted">
                          <span>Открыть мастерскую</span>
                          <span className="transition-transform group-hover:translate-x-1">→</span>
                        </div>
                      </Link>
                    </li>
                  ))}
                  {projects.data?.length === 0 && (
                    <li className="col-span-full rounded-xl border border-dashed border-line bg-surface/50 p-8 text-center">
                      <p className="font-heading text-base text-ink">У вас пока нет созданных проектов</p>
                      <p className="mt-1 text-sm text-muted">Заполните форму ниже, чтобы начать разработку первого приключения.</p>
                    </li>
                  )}
                </ul>
              </section>

              <section className="rounded-2xl border border-line bg-surface p-5 shadow-sm sm:p-6">
                <div className="mb-4 flex items-center gap-2 border-b border-line-soft pb-3">
                  <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-accent/15 text-accent">✦</span>
                  <div>
                    <h2 className="font-heading text-lg font-semibold text-ink">Создать новое приключение</h2>
                    <p className="text-xs text-muted">Задайте название и идею или замысел. Остальное можно доработать в студии.</p>
                  </div>
                </div>

                <form
                  className="flex flex-col gap-4"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (title.trim() && !create.isPending) create.mutate();
                  }}
                >
                  <label className="flex flex-col gap-1.5 text-sm">
                    <span className="font-medium text-ink">Название приключения</span>
                    <input
                      className="min-h-11 rounded-xl border border-line bg-raised px-3 text-sm text-ink transition-colors focus:border-accent focus:outline-none"
                      placeholder="Например: Тени над Озёрным краем"
                      value={title}
                      onChange={(e) => setTitle(e.target.value)}
                    />
                  </label>

                  <label className="flex flex-col gap-1.5 text-sm"><span className="font-medium text-ink">Идея мира</span>
                    <span className="text-xs text-muted">Назовите вселенную или опишите мир в нескольких фразах: мастер составит черновик, который вы сможете править.</span>
                    <textarea aria-label="Идея мира" className="rounded-xl border border-line bg-raised p-3 text-ink" value={idea} onChange={e => setIdea(e.target.value)} rows={3}
                      placeholder="Например: «Властелин колец», 3018 год, Братство выходит из Раздола…" />
                  </label>

                  <label className="flex flex-col gap-1.5 text-sm"><span className="font-medium text-ink">Замысел мира</span>
                    <textarea className="rounded-xl border border-line bg-raised p-3 text-ink" value={premise} onChange={e => setPremise(e.target.value)} rows={3} />
                  </label>

                  {create.error && (
                    <p className="rounded-lg border border-bad/30 bg-ember-bg p-3 text-sm text-bad" role="alert">
                      {create.error instanceof ApiError ? create.error.message : "не удалось создать проект"}
                    </p>
                  )}

                  <div className="flex items-center justify-between pt-2">
                    <p className="text-xs text-muted">
                      Игра начинается из вкладки <Link className="text-accent underline hover:opacity-80" to="/?tab=worlds">«Миры»</Link>: опубликованный мир запускается оттуда.
                    </p>
                    <button
                      className="btn btn-primary min-h-11 px-6 text-sm font-medium"
                      type="submit"
                      disabled={!title.trim() || create.isPending}
                    >
                      {create.isPending ? (idea.trim() ? "Мастер пишет черновик…" : "Создание проекта…") : "Создать проект"}
                    </button>
                  </div>
                </form>
              </section>
            </>
          )}
        </div>
      </main>
    </>
  );
}
