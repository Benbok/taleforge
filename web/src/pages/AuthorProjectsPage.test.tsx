import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Route, Routes } from "react-router-dom";
import { mockApi, renderWithClient } from "../author/testkit";
import { answerConfirm } from "../components/confirmKit";
import exampleV2 from "../author/adventure/adventure-v2.example.json";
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

function selectScenarioFile(document: unknown) {
  const file = Object.assign(new File([], "bell.json", { type: "application/json" }), {
    text: async () => JSON.stringify(document),
  });
  fireEvent.change(screen.getByLabelText("Файл приключения"), { target: { files: [file] } });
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

it("offers only file import and an empty scenario, and rejects v1 files", async () => {
  const mock = catalogue();
  renderStudio("/author");
  fireEvent.click(screen.getByRole("tab", { name: "Импорт JSON" }));

  const importPanel = within(screen.getByRole("region", { name: "Приключение из JSON" }));
  expect(importPanel.getAllByRole("button").map((button) => button.textContent)).toEqual([
    "Выбрать файл", "Создать пустой сценарий",
  ]);
  expect(importPanel.queryByRole("link")).toBeNull();
  expect(importPanel.queryByRole("textbox")).toBeNull();
  const openPicker = vi.spyOn(importPanel.getByLabelText("Файл приключения"), "click");
  fireEvent.click(importPanel.getByRole("button", { name: "Выбрать файл" }));
  expect(openPicker).toHaveBeenCalledOnce();

  selectScenarioFile({ schema_version: 1, title: "Склеп Давоса" });
  expect((await screen.findByRole("alert")).textContent).toContain("schema_version");
  expect(screen.queryByRole("heading", { name: "Склеп Давоса" })).toBeNull();

  selectScenarioFile(exampleV2);
  expect(await screen.findByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Изменить JSON" }));
  fireEvent.change(screen.getByLabelText("JSON приключения"), { target: { value: '{"schema_version":1}' } });
  fireEvent.click(screen.getByRole("button", { name: "Проверить и открыть граф" }));
  expect(screen.getByRole("alert").textContent).toContain("schema_version");
  expect(screen.getByRole("heading", { name: "Колокол Стеклянной бухты" })).toBeTruthy();
  expect(mock.calls.every((call) => call.method === "GET")).toBe(true);
});

it("constrains the blank adventure preview to the same readable column as a project editor", async () => {
  catalogue();
  renderStudio("/author?tab=adventure");
  fireEvent.click(screen.getByRole("button", { name: "Создать пустой сценарий" }));
  const heading = await screen.findByRole("heading", { name: "Новое приключение" });
  const main = heading.closest("main");
  expect(main).toBeTruthy();
  expect(main?.className).toContain("max-w-7xl");
  expect(main?.className).toContain("mx-auto");
  expect(main?.className).toContain("p-4 sm:p-6");
});

it("deletes a project card from the studio list after confirmation", async () => {
  const project = {
    id: "ap_delete_card",
    title: "Лишний проект",
    draft_revision: 1,
    budget_usd: null,
    status: "draft",
    latest_version: null,
    listed: true,
    imported_adventure: true,
  };
  let archived = false;
  const mock = mockApi(({ url, method }) => {
    if (url === "/api/author/projects" && method === "GET") {
      return { body: archived ? [] : [project] };
    }
    if (url === "/api/author/projects/ap_delete_card/archive" && method === "POST") {
      archived = true;
      return { status: 204, body: null };
    }
    return undefined;
  });
  renderStudio("/author");
  expect(await screen.findByText("Лишний проект")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Удалить проект" }));
  answerConfirm("Отмена");
  expect(archived).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Удалить проект" }));
  answerConfirm("Удалить проект");
  await waitFor(() => expect(screen.queryByText("Лишний проект")).toBeNull());
  expect(archived).toBe(true);
  expect(mock.calls.some((call) => call.url === "/api/author/projects/ap_delete_card/archive" && call.method === "POST")).toBe(true);
});

it("deletes an open project after confirmation and returns to the studio", async () => {
  const project = {
    id: "ap_delete_open",
    title: exampleV2.adventure.title,
    draft_revision: 1,
    budget_usd: null,
    status: "draft",
    latest_version: null,
    listed: true,
    imported_adventure: true,
  };
  let archived = false;
  const cover = {
    status: "idle", enabled: true, can_generate: true, stale: false, error: null,
    image_url: null as string | null, thumbnail_url: null as string | null,
  };
  mockApi(({ url, method }) => {
    if (url === "/api/author/projects/ap_delete_open/adventure-document" && method === "GET") {
      return { body: { id: "ap_delete_open", revision: 1, title: project.title, document: exampleV2 } };
    }
    if (url === "/api/author/projects/ap_delete_open/cover" && method === "GET") return { body: cover };
    if (url === "/api/author/projects/ap_delete_open/archive" && method === "POST") {
      archived = true;
      return { status: 204, body: null };
    }
    if (url === "/api/author/projects") return { body: archived ? [] : [project] };
    return undefined;
  });
  renderStudio("/author/ap_delete_open");
  expect(await screen.findByText(/Исходная ревизия 1/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Удалить проект" }));
  answerConfirm("Удалить проект");
  expect(await screen.findByRole("heading", { name: "Творческая студия" })).toBeTruthy();
  expect(archived).toBe(true);
  expect(await screen.findByText("У вас пока нет проектов JSON v2")).toBeTruthy();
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
  selectScenarioFile(exampleV2);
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
  const coverUrl = `/api/author/projects/${project.id}/cover`;
  let cover = {
    status: "idle", enabled: true, can_generate: true, stale: false, error: null,
    image_url: null as string | null, thumbnail_url: null as string | null,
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
    if (url === coverUrl) {
      if (method === "POST") {
        expect(body).toEqual({ request_key: expect.any(String), regenerate: false });
        expect(currentRev).toBe(3);
        cover = { ...cover, status: "ready", image_url: `${coverUrl}/image` };
      }
      return { body: cover };
    }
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
  const artwork = within(await screen.findByRole("region", { name: "Обложка мира" }));

  // Edit opening title, save new project revision, and verify JSON download link matches updated document
  fireEvent.click(screen.getByRole("button", { name: /\[Завязка\]/i }));
  fireEvent.change(screen.getByLabelText("Название узла"), { target: { value: "Обновлённая завязка" } });
  expect((artwork.getByRole("button", { name: "Создать обложку" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
  expect(await screen.findByText(/Сохранена новая ревизия 3/)).toBeTruthy();
  fireEvent.click(artwork.getByRole("button", { name: "Создать обложку" }));
  expect(await artwork.findByRole("button", { name: "Пересоздать обложку" })).toBeTruthy();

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
