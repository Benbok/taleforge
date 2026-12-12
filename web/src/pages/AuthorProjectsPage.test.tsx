import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Route, Routes } from "react-router-dom";
import { mockApi, renderWithClient } from "../author/testkit";
import type { User } from "../lib/types";
import { useAdventurePreview } from "../stores/adventurePreview";
import { useSession } from "../stores/session";
import AdminPage from "./AdminPage";
import AdventurePreviewPage from "./AdventurePreviewPage";
import AuthorProjectPage from "./AuthorProjectPage";
import AuthorProjectsPage from "./AuthorProjectsPage";

beforeEach(() => useSession.setState({ user: { id: "u_author", name: "Автор", platform_role: "admin" } as User }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); useSession.setState({ user: null }); useAdventurePreview.getState().clear(); });

function renderStudio(initialEntry = "/author") {
  return renderWithClient(
    <Routes>
      <Route path="/author" element={<AuthorProjectsPage />} />
      <Route path="/author/adventure/preview" element={<AdventurePreviewPage />} />
      <Route path="/author/adventure/:draftId" element={<AdventurePreviewPage />} />
      <Route path="/author/:projectId" element={<AuthorProjectPage />} />
    </Routes>,
    undefined,
    initialEntry,
  );
}

function catalogue() {
  return mockApi(({ url }) => {
    if (url === "/api/packs" || url === "/api/author/projects" || url === "/api/author/adventure-drafts") return { body: [] };
    if (url === "/api/admin/modules") return { body: [{ id: "mod_old", title: "Ранее загруженная книга", status: "review", maps: 0, pages: 3, counts: {}, pack_id: null }] };
    return undefined;
  });
}

it("previews the adventure example and keeps its graph after invalid JSON", async () => {
  const mock = catalogue();
  renderStudio("/author");
  fireEvent.click(screen.getByRole("tab", { name: "Импорт JSON" }));
  fireEvent.click(screen.getByRole("button", { name: "Открыть пример" }));
  expect(await screen.findByRole("heading", { name: "Склеп Давоса" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Расшифровать герб" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Найти семейный знак" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Договориться со сторожем" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Изменить JSON" }));
  fireEvent.change(screen.getByLabelText("JSON приключения"), { target: { value: '{"schema_version":99}' } });
  fireEvent.click(screen.getByRole("button", { name: "Проверить и открыть граф" }));
  expect(screen.getByRole("alert").textContent).toContain("schema_version");
  expect(screen.getByRole("heading", { name: "Склеп Давоса" })).toBeTruthy();
  expect(mock.calls.every((call) => call.method === "GET")).toBe(true);
});

it("checks a selected file before the author opens its graph", async () => {
  catalogue();
  const { default: example } = await import("../author/adventure/adventure-v1.example.json");
  renderStudio("/author?tab=adventure");
  const file = new File([], "davos.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: () => Promise.resolve(JSON.stringify(example)) });
  fireEvent.change(screen.getByLabelText("Файл приключения"), { target: { files: [file] } });
  expect((await screen.findByRole("status")).textContent).toContain("davos.json");
  expect(screen.queryByRole("heading", { name: "Склеп Давоса" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Проверить и открыть граф" }));
  expect(await screen.findByRole("heading", { name: "Склеп Давоса" })).toBeTruthy();
  expect(screen.queryByRole("textbox", { name: "JSON приключения" })).toBeNull();
});

it("saves an adventure draft and opens it from a fresh studio view", async () => {
  const url = "/api/author/adventure-drafts";
  let saved: { id: string; title: string; revision: number; document: unknown } | undefined;
  mockApi(({ url: path, method, body }) => {
    if (path === url) return { body: saved ? [saved] : [] };
    if (path.startsWith(`${url}/`) && method === "PUT") {
      const request = body as { expected_revision: number; document: unknown };
      expect(request.expected_revision).toBe(0);
      saved = { id: path.slice(url.length + 1), title: "Склеп Давоса", revision: 1, document: request.document };
      return { body: saved };
    }
    if (saved && path === `${url}/${saved.id}`) return { body: saved };
    return undefined;
  });
  const initial = renderStudio("/author?tab=adventure");
  fireEvent.click(screen.getByRole("button", { name: "Открыть пример" }));
  fireEvent.click(await screen.findByRole("button", { name: "Сохранить черновик" }));
  expect(await screen.findByText("Черновик сохранён.")).toBeTruthy();
  initial.unmount();
  useAdventurePreview.getState().clear();
  renderStudio("/author?tab=adventure");
  fireEvent.click(await screen.findByRole("button", { name: /Склеп Давоса/ }));
  expect(await screen.findByRole("heading", { name: "Склеп Давоса" })).toBeTruthy();
  expect(screen.getByText("Черновик · ревизия 1")).toBeTruthy();
});

it("moves a saved adventure to Projects and opens its graph", async () => {
  const { default: document } = await import("../author/adventure/adventure-v1.example.json");
  const draft = { id: "saved", title: document.adventure.title, revision: 2 };
  const project = { id: "ap_story", title: draft.title, draft_revision: 1, imported_adventure: true, listed: false };
  const mock = mockApi(({ url, method, body }) => {
    if (url === "/api/author/adventure-drafts") return { body: [draft] };
    if (url === "/api/author/adventure-drafts/saved" && method === "GET") return { body: { ...draft, document } };
    if (url === "/api/author/adventure-drafts/saved/project" && method === "POST") {
      expect(body).toEqual({ expected_revision: 2 });
      return { body: { project_id: project.id } };
    }
    if (url === "/api/author/projects/ap_story?view=summary") return { body: { project } };
    if (url === "/api/author/projects/ap_story/adventure-document") return { body: { ...draft, document } };
    return undefined;
  });
  renderStudio("/author?tab=adventure");
  fireEvent.click(await screen.findByRole("button", { name: /Склеп Давоса/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Перевести в проект" }));
  expect(await screen.findByText("Проект из JSON · Исходная ревизия 2")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Склеп Давоса" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Скачать JSON" })).toBeTruthy();
  expect(mock.socket).not.toHaveBeenCalled();
});

it("opens the existing book import and library from the author workspace without starting generation", async () => {
  const mock = catalogue();
  renderWithClient(<AuthorProjectsPage />, undefined, "/author");
  fireEvent.click(screen.getByRole("tab", { name: "Импорт кампаний" }));
  expect(await screen.findByLabelText("Книга приключения")).toBeTruthy();
  expect(await screen.findByText("Ранее загруженная книга")).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Создать новое приключение" })).toBeNull();
  expect(mock.calls.every((c) => c.method === "GET")).toBe(true);
  fireEvent.click(screen.getByRole("tab", { name: "Мои проекты" }));
  expect(await screen.findByRole("heading", { name: "Создать новое приключение" })).toBeTruthy();
  expect(screen.queryByLabelText("Книга приключения")).toBeNull();
});

it("redirects the old admin bookmark to the author import tab", async () => {
  const mock = catalogue();
  renderWithClient(<Routes>
    <Route path="/admin" element={<AdminPage />} />
    <Route path="/author" element={<AuthorProjectsPage />} />
  </Routes>, undefined, "/admin?tab=modules");
  expect(await screen.findByRole("heading", { name: "Творческая студия" })).toBeTruthy();
  await waitFor(() => expect(screen.getByRole("tab", { name: "Импорт кампаний" }).getAttribute("aria-selected")).toBe("true"));
  expect(await screen.findByLabelText("Книга приключения")).toBeTruthy();
  expect(mock.calls.every((c) => c.method === "GET")).toBe(true);
});

it("creates a universal world with an empty catalogue", async () => {
  const mock = mockApi(({ url, method }) => {
    if (url === "/api/author/projects" && method === "POST") return { status: 201, body: { id: "ap_world" } };
    if (url === "/api/author/projects") return { body: [] };
    return undefined;
  });
  renderWithClient(<Routes>
    <Route path="/author" element={<AuthorProjectsPage />} />
    <Route path="/author/:id" element={<p>Мир открыт</p>} />
  </Routes>, undefined, "/author");
  fireEvent.change(screen.getByLabelText("Название приключения"), { target: { value: "Острова" } });
  fireEvent.change(screen.getByLabelText("Замысел мира"), { target: { value: "Исследовать гавань" } });
  fireEvent.click(screen.getByRole("button", { name: "Создать проект" }));
  await screen.findByText("Мир открыт");
  const sent = mock.calls.find(c => c.method === "POST")!.body as { studio: { premise: string }; pack_id?: string };
  expect(sent.studio.premise).toBe("Исследовать гавань");
  expect(sent.pack_id).toBeUndefined();
  expect(mock.calls.some(c => c.url === "/api/packs")).toBe(false);
});

function startWithIdea(draft: { status?: number; body: unknown }) {
  const mock = mockApi(({ url, method }) => {
    if (url === "/api/author/projects" && method === "POST") return { status: 201, body: { id: "ap_world", draft_revision: 1 } };
    if (url === "/api/author/projects") return { body: [] };
    if (url === "/api/author/projects/ap_world/studio/draft") return draft;
    if (url === "/api/author/projects/ap_world/studio" && method === "PUT") return { body: { project_id: "ap_world", draft_revision: 2, fields: {} } };
    return undefined;
  });
  renderWithClient(<Routes>
    <Route path="/author" element={<AuthorProjectsPage />} />
    <Route path="/author/:id" element={<p>Мир открыт</p>} />
  </Routes>, undefined, "/author");
  fireEvent.change(screen.getByLabelText("Название приключения"), { target: { value: "Средиземье" } });
  fireEvent.change(screen.getByLabelText("Идея мира"), { target: { value: "Властелин колец, 3018 год" } });
  return mock;
}

it("starts from an idea: the new project is created, drafted and saved before the studio opens", async () => {
  const mock = startWithIdea({ body: { premise: "Девять идут из Раздола", world: "Средиземье", laws: "Кольцо искажает", start: "Шир" } });
  fireEvent.click(screen.getByRole("button", { name: "Создать проект" }));
  await screen.findByText("Мир открыт");
  const order = mock.calls.map(c => `${c.method} ${c.url}`);
  expect(order.indexOf("POST /api/author/projects")).toBeLessThan(order.indexOf("POST /api/author/projects/ap_world/studio/draft"));
  expect(order.indexOf("POST /api/author/projects/ap_world/studio/draft")).toBeLessThan(order.indexOf("PUT /api/author/projects/ap_world/studio"));
  const saved = mock.calls.find(c => c.method === "PUT")!.body as { expected_revision: number; fields: { title: string; laws: string; premise: string; secret_text: string } };
  expect(saved.expected_revision).toBe(1);
  expect(saved.fields).toMatchObject({ title: "Средиземье", laws: "Кольцо искажает", premise: "Девять идут из Раздола", secret_text: "" });
});

it("keeps the author's premise when an idea is given too", async () => {
  const mock = startWithIdea({ body: { premise: "DRAFT", world: "Средиземье" } });
  fireEvent.change(screen.getByLabelText("Замысел мира"), { target: { value: "Мой замысел" } });
  fireEvent.click(screen.getByRole("button", { name: "Создать проект" }));
  await screen.findByText("Мир открыт");
  const saved = mock.calls.find(c => c.method === "PUT")!.body as { fields: { premise: string; world: string } };
  expect(saved.fields).toMatchObject({ premise: "Мой замысел", world: "Средиземье" });
});

it("still opens the new project when the draft fails", async () => {
  const mock = startWithIdea({ status: 409, body: { detail: "Не удалось составить черновик по идее. Повторите попытку." } });
  fireEvent.click(screen.getByRole("button", { name: "Создать проект" }));
  await screen.findByText("Мир открыт");
  expect(mock.calls.some(c => c.method === "PUT")).toBe(false);
});

it("marks a published world that is hidden from the catalog", async () => {
  mockApi(({ url }) => {
    if (url === "/api/author/projects") return { body: [
      { id: "ap_a", title: "Виден", draft_revision: 2, status: "published", latest_version: 1, listed: true },
      { id: "ap_b", title: "Скрыт", draft_revision: 2, status: "published", latest_version: 1, listed: false },
    ] };
    return undefined;
  });
  renderWithClient(<AuthorProjectsPage />, undefined, "/author");
  expect(await screen.findByText("Скрыт из каталога")).toBeTruthy();
  expect(screen.getAllByText("Скрыт из каталога")).toHaveLength(1);
});
