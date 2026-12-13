import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import AdventurePreviewPage from "../../pages/AdventurePreviewPage";
import { useAdventurePreview } from "../../stores/adventurePreview";
import AdventureImport from "./AdventureImport";
import AdventureGraphEditor from "./AdventureGraphEditor";
import { useAdventureAssistantStore } from "./AdventureAssistant";
import {
  ADVENTURE_ASSISTANT_HOST,
  ADVENTURE_ASSISTANT_PATH,
  ADVENTURE_ASSISTANT_READY,
} from "./adventureAssistantWindow";
import ImportedAdventureProject from "./ImportedAdventureProject";
import type { AdventureDocumentV2 } from "./adventureDocument";
import { useSession } from "../../stores/session";

function importScenario(document: AdventureDocumentV2) {
  const file = Object.assign(new File([], "scenario.json", { type: "application/json" }), {
    text: async () => JSON.stringify(document),
  });
  fireEvent.change(screen.getByLabelText("Файл приключения"), { target: { files: [file] } });
}

function openDiscussion() {
  const host = document.createElement("div");
  host.id = ADVENTURE_ASSISTANT_HOST;
  document.body.append(host);
  const child = {
    closed: false,
    location: { pathname: ADVENTURE_ASSISTANT_PATH },
    document,
    focus: vi.fn(),
    close: vi.fn(() => host.remove()),
  };
  const open = vi.fn(() => child);
  vi.stubGlobal("open", open);

  const button = screen.getByRole("button", { name: "Обсудить узел" });
  fireEvent.click(button);
  expect(open).toHaveBeenCalledWith(ADVENTURE_ASSISTANT_PATH, "_blank");
  expect(screen.queryByRole("complementary", { name: "Ассистент узла" })).toBeNull();
  const ready = (origin: string) => new MessageEvent("message", {
    data: ADVENTURE_ASSISTANT_READY,
    origin,
    source: child as unknown as Window,
  });
  fireEvent(window, ready("https://other.test"));
  expect(host.childElementCount).toBe(0);
  fireEvent(window, ready(window.location.origin));
  fireEvent.click(button);
  expect(open).toHaveBeenCalledTimes(1);
  expect(child.focus).toHaveBeenCalledOnce();
  return host;
}

function sampleV2(): AdventureDocumentV2 {
  return {
    schema_version: 2,
    world: {
      title: "Полигон",
      description: "Тестовый мир",
      rules: [],
      locations: [{ id: "loc_a", title: "Узел А", description: "Первая точка", features: [] }],
      passages: [],
      factions: [],
      npcs: [{ id: "npc_1", title: "Страж", description: "У ворот", location_id: "loc_a", role: "Страж", motives: [], attitude: 0, known_fact_ids: [] }],
      objects: [],
      items: [{ id: "item_1", title: "Ключ", description: "Пропуск", location_id: "loc_a", hidden: false }],
    },
    adventure: {
      title: "Тестовый граф",
      premise: "Проверка редактора.",
      hero_requirements: [],
      pregenerated_heroes: [],
      main_quest_id: "q_main",
      quests: [{ id: "q_main", title: "Квест", description: "Дойти до финала.", task_ids: ["t_1"] }],
      tasks: [{
        id: "t_1", title: "Задача", description: "Открыть путь.", stakes: "Время.",
        completion: { mode: "all", predicates: [{ kind: "party_has_item", target_id: "item_1" }] },
        routes: [{ id: "r_1", title: "Маршрут", description: "Через сцену.", steps: [{ node_id: "n1", approach_id: "ap_check" }] }],
      }],
      facts: [],
      clues: [],
      initial_state: { node_id: "n0", location_id: "loc_a", existing_fact_ids: [], revealed_clue_ids: [], party_item_ids: [] },
      branches: [{ id: "br_a", title: "Ветка А" }, { id: "br_b", title: "Ветка Б" }],
      turns: [
        {
          number: 0,
          nodes: [{
            id: "n0", kind: "opening", title: "Старт", description: "Завязка",
            hook: "Повод", team_prompt: "Назовите отряд", guide_npc_id: "npc_1",
            shared: true, location_ids: ["loc_a"], npc_ids: ["npc_1"],
            npc_lines: [{ npc_id: "npc_1", text: "Приветствую." }],
          }],
        },
        {
          number: 1,
          nodes: [{
            id: "n1", kind: "scene", title: "Сцена 1", description: "Описание 1",
            branch_id: "br_a", location_ids: ["loc_a"], npc_ids: ["npc_1"],
            npc_lines: [{ npc_id: "npc_1", text: "Реплика 1" }],
            clue_ids: [], object_ids: [], objective: "Исходная задача",
            approaches: [{
              id: "ap_check", title: "Проверка", description: "Бросок",
              location_ids: ["loc_a"], requires: { mode: "all", predicates: [] },
              check: { trait: "int", difficulty: 11 },
              on_success: [{ kind: "give_item", target_id: "item_1" }],
              on_failure: [],
            }],
            unmatched: { description: "Не подходит", on_failure: [] },
          }],
        },
        {
          number: 2,
          nodes: [
            { id: "n2_end_a", kind: "ending", title: "Финал А", description: "Конец А", branch_id: "br_a" },
            { id: "n2_end_b", kind: "ending", title: "Финал Б", description: "Конец Б", branch_id: "br_b" },
          ],
        },
      ],
      transitions: [
        { id: "t0", from_node_id: "n0", to_node_id: "n1", trigger: { kind: "ready" } },
        { id: "t1_ok", from_node_id: "n1", to_node_id: "n2_end_a", trigger: { kind: "approach", approach_id: "ap_check", outcome: "success" } },
        { id: "t1_fail", from_node_id: "n1", to_node_id: "n2_end_b", trigger: { kind: "approach", approach_id: "ap_check", outcome: "failure" } },
        { id: "t1_unm", from_node_id: "n1", to_node_id: "n2_end_b", trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" } },
      ],
    },
  };
}

describe("AdventureGraphEditor & AdventureImport v2 cycle", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    useSession.setState({ user: null });
    useAdventurePreview.getState().clear();
    useAdventureAssistantStore.getState().clearAll();
  });

  it("keeps edits made while a project revision is saving", async () => {
    const document = sampleV2();
    const initial = { id: "d1", revision: 1, title: document.adventure.title, document };
    let finishSave: (() => void) | undefined;
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "PUT") {
        const submitted = JSON.parse(String(init.body)).document;
        return new Promise<Response>((resolve) => {
          finishSave = () => resolve(new Response(JSON.stringify({ ...initial, revision: 2, document: submitted })));
        });
      }
      return new Response(JSON.stringify(initial));
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter><ImportedAdventureProject projectId="project" /></MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    const goal = screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement;
    fireEvent.change(goal, { target: { value: "Первая правка" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await waitFor(() => expect(finishSave).toBeTypeOf("function"));
    fireEvent.change(goal, { target: { value: "Вторая правка" } });
    expect(screen.getByRole("button", { name: "Сохраняем…" })).toHaveProperty("disabled", true);
    await act(async () => finishSave?.());
    await screen.findByText(/Исходная ревизия 2/);
    expect(goal.value).toBe("Вторая правка");
    expect(screen.getByRole("button", { name: "Сохранить ревизию" })).toHaveProperty("disabled", false);
  });

  it("imports, edits objective and arrow, saves, reopens, exports, handles 409 conflict, and flags deleted transitions", async () => {
    useSession.setState({ user: { id: "u1", name: "Author", platform_role: "admin" } as never });
    let storedDoc = sampleV2();
    let storedRevision = 1;
    let triggerConflict = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url === "/api/author/adventure-drafts" && method === "GET") {
        return new Response(JSON.stringify([{ id: "d1", revision: storedRevision, title: storedDoc.adventure.title }]), { status: 200 });
      }
      if (url.startsWith("/api/author/adventure-drafts/") && method === "GET") {
        return new Response(JSON.stringify({ id: "d1", revision: storedRevision, title: storedDoc.adventure.title, document: storedDoc }), { status: 200 });
      }
      if (url.startsWith("/api/author/adventure-drafts/") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}"));
        if (triggerConflict) {
          return new Response(
            JSON.stringify({ detail: { message: "Черновик уже изменился", current_revision: 5 } }),
            { status: 409 },
          );
        }
        storedDoc = body.document;
        storedRevision = body.expected_revision + 1;
        return new Response(
          JSON.stringify({ id: url.split("/").pop(), revision: storedRevision, title: storedDoc.adventure.title, document: storedDoc }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/author"]}>
          <Routes>
            <Route path="/author" element={<AdventureImport />} />
            <Route path="/author/adventure/preview" element={<AdventurePreviewPage />} />
            <Route path="/author/adventure/:draftId" element={<AdventurePreviewPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // 1. Import JSON v2
    importScenario(sampleV2());

    expect(await screen.findByRole("heading", { name: "Тестовый граф" })).toBeTruthy();

    // 2. Select scene node n1 and edit objective
    fireEvent.click(screen.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    const objectiveInput = screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement;
    fireEvent.change(objectiveInput, { target: { value: "Новая цель после правки" } });

    // 3. Select transition t1_ok and redirect it to n2_end_b
    fireEvent.click(screen.getByRole("button", { name: /Проверка · успех → Финал А/i }));
    const targetSelect = screen.getByLabelText("Целевой узел стрелки") as HTMLSelectElement;
    fireEvent.change(targetSelect, { target: { value: "n2_end_b" } });

    // Note: now n2_end_a has no incoming transitions -> validation error shown before save;
    // Also test deleting node with incoming arrows is blocked!
    fireEvent.click(screen.getByRole("button", { name: /\[Финал\] Финал Б/i }));
    fireEvent.click(screen.getByRole("button", { name: "Удалить узел" }));
    expect(screen.getByText(/Нельзя удалить узел «Финал Б»/i)).toBeTruthy();

    // Restore t1_ok back to n2_end_a so graph is valid again, save, reopen, and verify export
    fireEvent.click(screen.getByRole("button", { name: /Проверка · успех → Финал Б/i }));
    fireEvent.change(screen.getByLabelText("Целевой узел стрелки"), { target: { value: "n2_end_a" } });

    // Save draft
    fireEvent.click(screen.getByRole("button", { name: "Сохранить черновик" }));
    await waitFor(() => expect(screen.getByText("Черновик сохранён.")).toBeTruthy());

    // Check exported JSON href reflects edited objective
    const downloadLink = screen.getByRole("link", { name: "Скачать JSON" }) as HTMLAnchorElement;
    const exported = JSON.parse(decodeURIComponent(downloadLink.getAttribute("href")!.split(",")[1]));
    expect(exported.adventure.turns[1].nodes[0].objective).toBe("Новая цель после правки");

    // 4. Simulate second tab 409 conflict: local edits stay intact and saved revision is shown
    fireEvent.click(screen.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    fireEvent.change(screen.getByLabelText("Ближайшая задача узла"), { target: { value: "Локальная правка в конфликте" } });
    triggerConflict = true;
    fireEvent.click(screen.getByRole("button", { name: "Сохранить изменения" }));
    expect(await screen.findByText(/Уже сохранена ревизия 5/i)).toBeTruthy();
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Локальная правка в конфликте");

    // 5. Delete a transition and verify error appears in the graph before saving
    fireEvent.click(screen.getByRole("button", { name: /Проверка · успех → Финал А/i }));
    fireEvent.click(screen.getByRole("button", { name: "Удалить стрелку" }));
    expect(screen.getByText(/Ошибки графа/i)).toBeTruthy();
    expect(screen.getAllByText(/отсутствует переход для \(ap_check, success\)/i).length).toBeGreaterThanOrEqual(2);
  });

  it("creates an empty valid v2 scenario, supports undo/redo, outcome slots, and quick-fix wiring", async () => {
    useSession.setState({ user: { id: "u1", name: "Author", platform_role: "admin" } as never });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/author"]}>
          <Routes>
            <Route path="/author" element={<AdventureImport />} />
            <Route path="/author/adventure/preview" element={<AdventurePreviewPage />} />
            <Route path="/author/adventure/:draftId" element={<AdventurePreviewPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Создать пустой сценарий" }));
    expect(await screen.findByRole("heading", { name: "Новое приключение" })).toBeTruthy();
    expect(screen.queryByText(/Ошибки графа/i)).toBeNull();

    // Edit title & premise inline, then undo and redo
    fireEvent.click(screen.getByRole("button", { name: "Название и завязка" }));
    const titleInput = screen.getByLabelText("Название приключения") as HTMLInputElement;
    fireEvent.change(titleInput, { target: { value: "Обновлённый сюжет" } });
    expect(screen.getByRole("heading", { name: "Обновлённый сюжет" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Отменить" }));
    expect(screen.getByRole("heading", { name: "Новое приключение" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(screen.getByRole("heading", { name: "Обновлённый сюжет" })).toBeTruthy();

    // Add an approach to Первая сцена -> triggers missing output errors, then quick-wire from error banner
    fireEvent.click(screen.getByRole("button", { name: /\[Сцена\] Первая сцена/i }));
    fireEvent.click(screen.getByRole("tab", { name: /Подходы и выходы/i }));
    fireEvent.click(screen.getByRole("button", { name: "+ Подход" }));

    expect(screen.getByText(/Ошибки графа/i)).toBeTruthy();
    const quickButtons = screen.getAllByRole("button", { name: "+ Финал и связать" });
    expect(quickButtons.length).toBeGreaterThanOrEqual(1);
    fireEvent.click(quickButtons[0]);
    fireEvent.click(screen.getAllByRole("button", { name: "+ Финал и связать" })[0]);
    expect(screen.queryByText(/Ошибки графа/i)).toBeNull();
  });

  it("supports node discussion in a separate tab and returns edits to the preview and saved draft", async () => {
    useSession.setState({ user: { id: "u_auth", name: "Author", platform_role: "admin" } as never });
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 390 });

    let storedDoc = sampleV2();
    let resolveFirstReply: ((res: Response) => void) | undefined;
    let resolveLateReply: ((res: Response) => void) | undefined;
    let assistantCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url === "/api/author/adventure-drafts" && method === "GET") {
        return new Response("[]", { status: 200 });
      }
      if (url === "/api/author/adventure-assistant/messages" && method === "POST") {
        assistantCalls += 1;
        const body = JSON.parse(String(init?.body ?? "{}"));
        if (assistantCalls === 1) {
          expect(body.source.kind).toBe("preview");
          expect(body.node_id).toBe("n1");
          return new Promise<Response>((resolve) => {
            resolveFirstReply = (r) => resolve(r);
          });
        }
        if (assistantCalls === 4) {
          return new Promise<Response>((resolve) => { resolveLateReply = resolve; });
        }
        return new Response(
          JSON.stringify({
            message: "Уточнил задачу сцены.",
            node_id: body.node_id,
            base_revision: 0,
            proposal: {
              node_id: body.node_id,
              base_revision: 0,
              changes: [
                {
                  field: "objective",
                  npc_id: null,
                  npc_title: null,
                  line_index: null,
                  before: "Исходная задача",
                  after: "Уточнённая цель от ИИ",
                },
                ...(assistantCalls === 2 ? [{
                  field: "author_notes", npc_id: null, npc_title: null, line_index: null,
                  before: "", after: "Если спросят об условиях, связной объясняет договор.",
                }] : []),
              ],
            },
          }),
          { status: 200 },
        );
      }
      if (url.startsWith("/api/author/adventure-drafts/") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}"));
        storedDoc = body.document;
        return new Response(
          JSON.stringify({
            id: url.split("/").pop(),
            revision: 1,
            title: storedDoc.adventure.title,
            document: storedDoc,
          }),
          { status: 200 },
        );
      }
      if (url.startsWith("/api/author/adventure-drafts/") && method === "GET") {
        return new Response(
          JSON.stringify({ id: url.split("/").pop(), revision: 1, title: storedDoc.adventure.title, document: storedDoc }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/author"]}>
          <Routes>
            <Route path="/author" element={<AdventureImport />} />
            <Route path="/author/adventure/preview" element={<AdventurePreviewPage />} />
            <Route path="/author/adventure/:draftId" element={<AdventurePreviewPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // Import v2 and open node n1
    importScenario(sampleV2());
    fireEvent.click(await screen.findByRole("button", { name: /\[Сцена\] Сцена 1/i }));

    const discussionTab = openDiscussion();
    const aside = screen.getByRole("complementary", { name: "Ассистент узла" });
    expect(aside.parentElement).toBe(discussionTab);
    expect(aside.textContent).toContain("Узел: Сцена 1 · n1");

    // Send first request while on n1, then switch to n2_end_a before reply resolves
    fireEvent.change(screen.getByLabelText("Сообщение ассистенту"), { target: { value: "Сделай описание ярче" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    await waitFor(() => expect(resolveFirstReply).toBeTypeOf("function"));

    fireEvent.click(screen.getByRole("button", { name: /\[Финал\] Финал А/i }));
    expect(aside.textContent).toContain("Узел: Финал А · n2_end_a");

    await act(async () => {
      resolveFirstReply?.(
        new Response(
          JSON.stringify({
            message: "Предложение для первой сцены.",
            node_id: "n1",
            base_revision: 0,
            proposal: {
              node_id: "n1",
              base_revision: 0,
              changes: [
                {
                  field: "description",
                  npc_id: null,
                  npc_title: null,
                  line_index: null,
                  before: "Описание 1",
                  after: "Отклонённый вариант",
                },
              ],
            },
          }),
          { status: 200 },
        ),
      );
    });

    // Proposal keeps original node n1 context even though n2_end_a is now active
    expect(await screen.findByText("Правки узла: Сцена 1 (n1)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Отклонить" }));
    expect(await screen.findByText("Отклонено")).toBeTruthy();

    // Switch back to n1, send clarification, edit proposal inline, apply, save draft, and test undo
    fireEvent.click(screen.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    fireEvent.change(screen.getByLabelText("Сообщение ассистенту"), { target: { value: "Уточни задачу" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(await screen.findByText("Уточнённая цель от ИИ")).toBeTruthy();

    expect(screen.getByText("Заметки мастеру")).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: "Редактировать" })[0]);
    fireEvent.change(screen.getByLabelText("Редактировать: Задача сцены"), {
      target: { value: "Авторски уточнённая цель" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Готово" }));
    fireEvent.click(screen.getByRole("button", { name: "Применить к черновику" }));

    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Авторски уточнённая цель");
    expect(screen.getByText("Применено")).toBeTruthy();

    // Save first draft -> preserves history (both cards) after route transition to /author/adventure/:draftId
    fireEvent.click(screen.getByRole("button", { name: "Сохранить черновик" }));
    await waitFor(() => expect(screen.getByText("Черновик сохранён.")).toBeTruthy());
    expect(screen.getAllByText("Правки узла: Сцена 1 (n1)")).toHaveLength(2);
    expect(storedDoc.adventure.turns[1].nodes[0].author_notes).toBe("Если спросят об условиях, связной объясняет договор.");

    // Undo succeeds when untouched
    fireEvent.click(screen.getByRole("button", { name: "Отменить применение" }));
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Исходная задача");
    expect(screen.getByText("Отменено")).toBeTruthy();
    expect(useAdventurePreview.getState().document?.adventure.turns[1].nodes[0].author_notes).toBeUndefined();

    // Send another suggestion, apply it, then edit field manually -> undo is blocked
    fireEvent.change(screen.getByLabelText("Сообщение ассистенту"), { target: { value: "Повтори задачу" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(await screen.findByText("Уточнённая цель от ИИ")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Применить к черновику" }));
    fireEvent.change(screen.getByLabelText("Ближайшая задача узла"), { target: { value: "Ручная правка после применения" } });
    fireEvent.click(screen.getByRole("button", { name: "Отменить применение" }));
    expect(await screen.findByText(/уже редактировалось после применения/i)).toBeTruthy();
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Ручная правка после применения");

    fireEvent.change(screen.getByLabelText("Сообщение ассистенту"), { target: { value: "Ещё один вопрос" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    await waitFor(() => expect(resolveLateReply).toBeTypeOf("function"));
    act(() => useSession.getState().signOut());
    await act(async () => {
      resolveLateReply?.(new Response(JSON.stringify({ message: "Поздний ответ", node_id: "n1" })));
    });
    expect(Object.keys(useAdventureAssistantStore.getState().threads)).toHaveLength(0);
  });

  it("handles independent neighbor edits, field conflict comparison, and saving in project editor", async () => {
    useSession.setState({ user: { id: "u_auth", name: "Author", platform_role: "admin" } as never });
    let storedDoc = sampleV2();
    let callCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url === "/api/author/projects/p1/adventure-document" && method === "GET") {
          return new Response(
            JSON.stringify({ id: "draft-proj-1", revision: 1, title: storedDoc.adventure.title, document: storedDoc }),
            { status: 200 },
          );
        }
        if (url === "/api/author/projects/p1/adventure-document" && method === "PUT") {
          const body = JSON.parse(String(init?.body ?? "{}"));
          storedDoc = body.document;
          return new Response(
            JSON.stringify({ id: "draft-proj-1", revision: 2, title: storedDoc.adventure.title, document: storedDoc }),
            { status: 200 },
          );
        }
        if (url === "/api/author/adventure-assistant/messages" && method === "POST") {
          callCount += 1;
          const body = JSON.parse(String(init?.body ?? "{}"));
          expect(body.source.kind).toBe("project");
          expect(body.source.project_id).toBe("p1");
          if (callCount === 1) {
            return new Response(
              JSON.stringify({
                message: "Обновил описание сцены.",
                node_id: "n1",
                base_revision: 1,
                proposal: {
                  node_id: "n1",
                  base_revision: 1,
                  changes: [
                    {
                      field: "description",
                      npc_id: null,
                      npc_title: null,
                      line_index: null,
                      before: "Описание 1",
                      after: "Описание от ИИ",
                    },
                  ],
                },
              }),
              { status: 200 },
            );
          }
          return new Response(
            JSON.stringify({
              message: "Предлагаю новую задачу.",
              node_id: "n1",
              base_revision: 1,
              proposal: {
                node_id: "n1",
                base_revision: 1,
                changes: [
                  {
                    field: "objective",
                    npc_id: null,
                    npc_title: null,
                    line_index: null,
                    before: "Исходная задача",
                    after: "Задача от ИИ",
                  },
                ],
              },
            }),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ImportedAdventureProject projectId="p1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    openDiscussion();

    // 1. Assistant proposes changing description; author edits neighboring field (title) before applying
    fireEvent.change(screen.getByLabelText("Сообщение ассистенту"), { target: { value: "Улучши описание" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(await screen.findByText("Описание от ИИ")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Название узла"), { target: { value: "Сцена 1 (ручной заголовок)" } });
    fireEvent.click(screen.getByRole("button", { name: "Применить к черновику" }));

    expect((screen.getByLabelText("Название узла") as HTMLInputElement).value).toBe("Сцена 1 (ручной заголовок)");
    expect((screen.getByLabelText("Описание (текст сцены)") as HTMLTextAreaElement).value).toBe("Описание от ИИ");

    // 2. Assistant proposes changing objective; author edits objective -> conflict comparison appears and manual edit stays
    fireEvent.change(screen.getByLabelText("Сообщение ассистенту"), { target: { value: "Обнови задачу" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(await screen.findByText("Задача от ИИ")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Ближайшая задача узла"), { target: { value: "Моя ручная задача" } });
    fireEvent.click(screen.getByRole("button", { name: "Применить к черновику" }));

    expect(await screen.findByText(/Поле изменилось в черновике/i)).toBeTruthy();
    expect(screen.getByText(/Сейчас в черновике: Моя ручная задача/)).toBeTruthy();
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Моя ручная задача");

    fireEvent.change(screen.getByLabelText("Ближайшая задача узла"), { target: { value: "Следующая ручная задача" } });
    fireEvent.click(screen.getByRole("button", { name: "Заменить текущим предложением" }));
    expect(await screen.findByText(/Сейчас в черновике: Следующая ручная задача/)).toBeTruthy();
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Следующая ручная задача");
    fireEvent.click(screen.getByRole("button", { name: "Заменить текущим предложением" }));
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Задача от ИИ");

    // 3. Save project revision -> saves both manual title/objective and applied AI description
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Исходная ревизия 2/);
    expect(storedDoc.adventure.turns[1].nodes[0].title).toBe("Сцена 1 (ручной заголовок)");
    expect(storedDoc.adventure.turns[1].nodes[0].description).toBe("Описание от ИИ");
    const savedNode = storedDoc.adventure.turns[1].nodes[0];
    expect(savedNode.kind === "scene" ? savedNode.objective : null).toBe("Задача от ИИ");
  });
});

it("edits interaction context and approach activation without inventing blank values", () => {
  const document = sampleV2();
  const onChange = vi.fn();
  render(<AdventureGraphEditor document={document} onChange={onChange} />);

  fireEvent.click(screen.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.change(screen.getByLabelText(/Контекст для свободных вопросов/), {
    target: { value: "Можно показать журнал у стены." },
  });
  let next = onChange.mock.calls.at(-1)?.[0] as AdventureDocumentV2;
  let scene = next.adventure.turns[1].nodes[0];
  expect(scene.kind === "scene" ? scene.interaction_context : null).toBe("Можно показать журнал у стены.");

  fireEvent.change(screen.getByLabelText(/Контекст для свободных вопросов/), { target: { value: "   " } });
  next = onChange.mock.calls.at(-1)?.[0] as AdventureDocumentV2;
  scene = next.adventure.turns[1].nodes[0];
  expect(scene.kind === "scene" ? scene.interaction_context : "missing").toBeUndefined();

  fireEvent.click(screen.getByRole("tab", { name: /Подходы и выходы/ }));
  fireEvent.change(screen.getByLabelText("Триггер заявки подхода 1"), {
    target: { value: "Считается попытка уговорить стража." },
  });
  next = onChange.mock.calls.at(-1)?.[0] as AdventureDocumentV2;
  scene = next.adventure.turns[1].nodes[0];
  expect(scene.kind === "scene" ? scene.approaches[0].activation : null).toBe("Считается попытка уговорить стража.");

  fireEvent.change(screen.getByLabelText("Триггер заявки подхода 1"), { target: { value: "   " } });
  next = onChange.mock.calls.at(-1)?.[0] as AdventureDocumentV2;
  scene = next.adventure.turns[1].nodes[0];
  expect(scene.kind === "scene" ? scene.approaches[0].activation : "missing").toBeUndefined();
});
