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
    if (url === "/api/author/projects" || url === "/api/author/adventure-drafts") return { body: [] };
    return undefined;
  });
}

it("keeps only My Projects and Import JSON tabs, without legacy create form or campaign import", async () => {
  catalogue();
  renderStudio("/author");
  expect(screen.getByRole("tab", { name: "Мои проекты" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Импорт JSON" })).toBeTruthy();
  expect(screen.queryByRole("tab", { name: "Импорт кампаний" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Создать новое приключение" })).toBeNull();
  expect(await screen.findByText("У вас пока нет проектов JSON v2")).toBeTruthy();
});

it("offers only v2 schema and example downloads and rejects v1 JSON with schema_version error", async () => {
  const mock = catalogue();
  renderStudio("/author");
  fireEvent.click(screen.getByRole("tab", { name: "Импорт JSON" }));

  expect(screen.getByRole("link", { name: "Скачать схему v2" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Скачать пример v2" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Скачать схему v1" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Открыть пример" })).toBeNull();

  // v1 document is rejected before preview
  fireEvent.change(screen.getByLabelText("JSON приключения"), {
    target: { value: JSON.stringify({ schema_version: 1, title: "Склеп Давоса" }) },
  });
  fireEvent.click(screen.getByRole("button", { name: "Проверить и открыть граф" }));
  expect(screen.getByRole("alert").textContent).toContain("schema_version");
  expect(screen.queryByRole("heading", { name: "Склеп Давоса" })).toBeNull();

  // v2 example opens cleanly and keeps graph after invalid JSON in modal editor
  fireEvent.click(screen.getByRole("button", { name: "Открыть пример v2" }));
  expect(await screen.findByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Изменить JSON" }));
  fireEvent.change(screen.getByLabelText("JSON приключения"), { target: { value: '{"schema_version":1}' } });
  fireEvent.click(screen.getByRole("button", { name: "Проверить и открыть граф" }));
  expect(screen.getByRole("alert").textContent).toContain("schema_version");
  expect(screen.getByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();
  expect(mock.calls.every((call) => call.method === "GET")).toBe(true);
});

it("checks a selected v2 file before the author opens its graph", async () => {
  catalogue();
  const { default: exampleV2 } = await import("../author/adventure/adventure-v2.example.json");
  renderStudio("/author?tab=adventure");
  const file = new File([], "bell.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: () => Promise.resolve(JSON.stringify(exampleV2)) });
  fireEvent.change(screen.getByLabelText("Файл приключения"), { target: { files: [file] } });
  expect((await screen.findByRole("status")).textContent).toContain("bell.json");
  expect(screen.queryByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Проверить и открыть граф" }));
  expect(await screen.findByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();
  expect(screen.queryByRole("textbox", { name: "JSON приключения" })).toBeNull();
});

it("saves a v2 adventure draft and reopens it from a fresh studio view", async () => {
  const url = "/api/author/adventure-drafts";
  let saved: { id: string; title: string; revision: number; document: unknown } | undefined;
  mockApi(({ url: path, method, body }) => {
    if (path === url) return { body: saved ? [saved] : [] };
    if (path.startsWith(`${url}/`) && method === "PUT") {
      const request = body as { expected_revision: number; document: unknown };
      expect(request.expected_revision).toBe(0);
      saved = { id: path.slice(url.length + 1), title: "Колокол Стеклянной бухты", revision: 1, document: request.document };
      return { body: saved };
    }
    if (saved && path === `${url}/${saved.id}`) return { body: saved };
    return undefined;
  });
  const initial = renderStudio("/author?tab=adventure");
  fireEvent.click(screen.getByRole("button", { name: "Открыть пример v2" }));
  fireEvent.click(await screen.findByRole("button", { name: "Сохранить черновик" }));
  expect(await screen.findByText("Черновик сохранён.")).toBeTruthy();
  initial.unmount();
  useAdventurePreview.getState().clear();
  renderStudio("/author?tab=adventure");
  fireEvent.click(await screen.findByRole("button", { name: /Колокол Стеклянной бухты/ }));
  expect(await screen.findByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();
  expect(screen.getByText("Черновик · ревизия 1")).toBeTruthy();
});

it("moves a saved v2 adventure to Projects, opens it, saves a new revision, and provides JSON download", async () => {
  const { default: initialDoc } = await import("../author/adventure/adventure-v2.example.json");
  let currentDoc = structuredClone(initialDoc);
  let currentRev = 2;
  const draft = { id: "saved", title: currentDoc.adventure.title, revision: currentRev };
  const project = {
    id: "ap_story",
    title: draft.title,
    draft_revision: currentRev,
    imported_adventure: true,
    listed: true,
    status: "draft",
  };
  const mock = mockApi(({ url, method, body }) => {
    if (url === "/api/author/adventure-drafts") return { body: [draft] };
    if (url === "/api/author/adventure-drafts/saved" && method === "GET") return { body: { ...draft, document: currentDoc } };
    if (url === "/api/author/adventure-drafts/saved/project" && method === "POST") {
      expect(body).toEqual({ expected_revision: 2 });
      return { body: { project_id: project.id } };
    }
    if (url === "/api/author/projects") return { body: [project] };
    if (url === "/api/author/projects/ap_story?view=summary") return { body: { project } };
    if (url === "/api/author/projects/ap_story/adventure-document" && method === "GET") {
      return { body: { id: "saved", revision: currentRev, title: currentDoc.adventure.title, document: currentDoc } };
    }
    if (url === "/api/author/projects/ap_story/adventure-document" && method === "PUT") {
      const req = body as { expected_revision: number; document: typeof currentDoc };
      expect(req.expected_revision).toBe(currentRev);
      currentDoc = req.document;
      currentRev += 1;
      return { body: { id: "saved", revision: currentRev, title: currentDoc.adventure.title, document: currentDoc } };
    }
    return undefined;
  });

  renderStudio("/author?tab=adventure");
  fireEvent.click(await screen.findByRole("button", { name: /Колокол Стеклянной бухты/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Перевести в проект" }));
  expect(await screen.findByText("Проект из JSON · Исходная ревизия 2")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();

  // Edit opening title, save new project revision, and verify JSON download link matches updated document
  fireEvent.click(screen.getByRole("button", { name: /\[Завязка\]/i }));
  fireEvent.change(screen.getByLabelText("Название узла"), { target: { value: "Обновлённая завязка" } });
  fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
  expect(await screen.findByText(/Сохранена новая ревизия 3/)).toBeTruthy();

  const downloadLink = screen.getByRole("link", { name: "Скачать JSON" }) as HTMLAnchorElement;
  const exported = JSON.parse(decodeURIComponent(downloadLink.getAttribute("href")!.split(",")[1]));
  expect(exported.adventure.turns[0].nodes[0].title).toBe("Обновлённая завязка");
  expect(mock.socket).not.toHaveBeenCalled();
});

it("redirects old admin bookmark and ?tab=import link to Import JSON", async () => {
  const mock = catalogue();
  renderWithClient(
    <Routes>
      <Route path="/admin" element={<AdminPage />} />
      <Route path="/author" element={<AuthorProjectsPage />} />
    </Routes>,
    undefined,
    "/admin?tab=modules",
  );
  expect(await screen.findByRole("heading", { name: "Творческая студия" })).toBeTruthy();
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Импорт JSON" }).getAttribute("aria-selected")).toBe("true"),
  );
  expect(await screen.findByLabelText("Файл приключения")).toBeTruthy();
  expect(mock.calls.every((c) => c.method === "GET")).toBe(true);
});

it("lists v2 projects in My Projects and marks hidden ones", async () => {
  mockApi(({ url }) => {
    if (url === "/api/author/projects") {
      return {
        body: [
          { id: "ap_a", title: "Виден", draft_revision: 2, status: "draft", listed: true, imported_adventure: true },
          { id: "ap_b", title: "Скрыт", draft_revision: 3, status: "draft", listed: false, imported_adventure: true },
        ],
      };
    }
    return undefined;
  });
  renderWithClient(<AuthorProjectsPage />, undefined, "/author");
  expect(await screen.findByText("Виден")).toBeTruthy();
  expect(screen.getByText("Скрыт из каталога")).toBeTruthy();
  expect(screen.getAllByText("Скрыт из каталога")).toHaveLength(1);
});
