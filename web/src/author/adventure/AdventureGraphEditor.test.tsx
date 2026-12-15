import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../../components/confirmKit";
import AdventurePreviewPage from "../../pages/AdventurePreviewPage";
import { useAdventurePreview } from "../../stores/adventurePreview";
import AdventureImport from "./AdventureImport";
import AdventureGraphEditor from "./AdventureGraphEditor";
import {
  adventureAssistantThreadKey,
  resetAdventureAssistantStore,
  useAdventureAssistantStore,
} from "./AdventureAssistantPanel";
import { authoring } from "../../lib/authoring";
import { ApiError } from "../../lib/api";
import type { GraphEditConflict, GraphEditDependency, GraphEditPreview, GraphEditReply } from "../../lib/api.gen";
import ImportedAdventureProject from "./ImportedAdventureProject";
import type { AdventureDocumentV2, ApproachV2 } from "./adventureDocument";
import { useSession } from "../../stores/session";

function importScenario(document: AdventureDocumentV2) {
  const file = Object.assign(new File([], "scenario.json", { type: "application/json" }), {
    text: async () => JSON.stringify(document),
  });
  fireEvent.change(screen.getByLabelText("Файл приключения"), { target: { files: [file] } });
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
    resetAdventureAssistantStore();
  });

  it("previews only the first turn and restores the preview on closing fullscreen", () => {
    render(<AdventureGraphEditor document={sampleV2()} onChange={vi.fn()} />);
    const expand = screen.getByRole("button", { name: "На весь экран" });
    expect(screen.getByText("n0", { exact: true })).toBeTruthy();
    expect(screen.queryByText("n2_end_a", { exact: true })).toBeNull();
    const previousOverflow = document.body.style.overflow;

    fireEvent.click(expand);
    const dialog = screen.getByRole("dialog", { name: "Карточки графа по ходам" });
    expect(within(dialog).getByText("n2_end_a", { exact: true })).toBeTruthy();
    expect(document.body.style.overflow).toBe("hidden");
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("n2_end_a", { exact: true })).toBeNull();
    expect(document.body.style.overflow).toBe(previousOverflow);
    expect(document.activeElement).toBe(expand);

    fireEvent.click(expand);
    fireEvent.click(screen.getByRole("button", { name: "Свернуть" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("lays out turns top to bottom and opens the inspector from a fullscreen arrow", () => {
    const { container } = render(<AdventureGraphEditor document={sampleV2()} onChange={vi.fn()} />);
    const ui = within(container);
    fireEvent.click(ui.getByRole("button", { name: "На весь экран" }));
    const card = (id: string) => ui.getByText(id, { exact: true }).closest("button")!;
    const first = card("n0");
    const second = card("n1");
    const finalA = card("n2_end_a");
    const finalB = card("n2_end_b");
    const px = (value: string) => Number.parseFloat(value);
    expect(px(second.style.top)).toBeGreaterThan(px(first.style.top) + px(first.style.height));
    expect(px(finalA.style.top)).toBeGreaterThan(px(second.style.top) + px(second.style.height));
    expect(finalA.style.top).toBe(finalB.style.top);
    expect(px(finalB.style.left)).toBeGreaterThan(px(finalA.style.left));
    const arrow = ui.getByLabelText(/^Стрелка t0:/);
    const d = arrow.querySelector("path")!.getAttribute("d")!;
    const points = d.match(/-?\d+(?:\.\d+)?/g)!.map(Number);
    expect(points[0]).toBe(px(first.style.left) + px(first.style.width) / 2);
    expect(points[1]).toBe(px(first.style.top) + px(first.style.height));
    expect(points.at(-1)).toBe(px(second.style.top));
    fireEvent.click(arrow);
    expect(ui.getByRole("heading", { name: "Параметры стрелки" })).toBeTruthy();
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

it("edits a whole node through its JSON tab and rejects broken replacements", () => {
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);

  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));

  const textarea = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
  const original = document.adventure.turns[1].nodes[0];
  expect(JSON.parse(textarea.value).id).toBe(original.id);

  // Полная замена текста узла: меняем заголовок и описание целиком.
  fireEvent.change(textarea, {
    target: { value: JSON.stringify({ ...original, title: "Сцена из JSON", description: "Описание из JSON" }) },
  });
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));

  let next = onChange.mock.calls.at(-1)?.[0] as AdventureDocumentV2;
  const replaced = next.adventure.turns[1].nodes[0];
  expect(replaced.title).toBe("Сцена из JSON");
  expect(replaced.description).toBe("Описание из JSON");
  expect(next.adventure.turns[1].nodes).toHaveLength(document.adventure.turns[1].nodes.length);
  expect(onChange).toHaveBeenCalledTimes(1);

  // Битый JSON не применяется и показывает путь к ошибке.
  fireEvent.change(textarea, { target: { value: '{"kind": "scene",' } });
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));
  expect(ui.getByRole("alert").textContent).toMatch(/Некорректный JSON/);
  expect(onChange).toHaveBeenCalledTimes(1);

  // Сброс возвращает текст действующего узла.
  fireEvent.click(ui.getByRole("button", { name: "Сбросить к узлу" }));
  expect(JSON.parse((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).title).toBe("Сцена 1");
  expect(ui.queryByRole("alert")).toBeNull();
});

it("applies related node and transition edits through the whole-document JSON mode", () => {
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);

  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));

  // По одному куску такая правка невозможна: подход ещё не имеет перехода.
  const node = document.adventure.turns[1].nodes[0];
  const approach = {
    id: "ap_refuse",
    title: "Отказаться",
    description: "Отряд отказывается.",
    location_ids: ["loc_a"],
    requires: { mode: "all", predicates: [] },
    check: null,
    on_success: [],
    on_failure: [],
  };
  fireEvent.change(ui.getByLabelText("JSON узла"), {
    target: { value: JSON.stringify({ ...node, approaches: [...(node as { approaches: unknown[] }).approaches, approach] }) },
  });
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));
  const alert = ui.getByRole("alert").textContent ?? "";
  expect(alert).toMatch(/ap_refuse/);
  expect(alert).toMatch(/Документ целиком/);
  expect(onChange).not.toHaveBeenCalled();

  // В режиме всего документа подход и переход применяются вместе.
  fireEvent.click(ui.getByRole("button", { name: "Документ целиком" }));
  const documentArea = ui.getByLabelText("JSON документа") as HTMLTextAreaElement;
  const edited = JSON.parse(documentArea.value) as AdventureDocumentV2;
  // Неприменённая правка узла уже перенесена в документ — добавляем только переход.
  const editedScene = edited.adventure.turns[1].nodes[0] as { id: string; approaches: Array<{ id: string }> };
  expect(editedScene.approaches.some((candidate) => candidate.id === "ap_refuse")).toBe(true);
  edited.adventure.transitions.push({
    id: "t_refuse",
    from_node_id: "n1",
    to_node_id: "n2_end_b",
    trigger: { kind: "approach", approach_id: "ap_refuse", outcome: "success" },
  } as AdventureDocumentV2["adventure"]["transitions"][number]);
  fireEvent.change(documentArea, { target: { value: JSON.stringify(edited) } });
  fireEvent.click(ui.getByRole("button", { name: "Узел" }));
  fireEvent.click(ui.getByRole("button", { name: "Документ целиком" }));
  fireEvent.click(ui.getAllByRole("button", { name: /^\[Финал\]/ })[0]);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "Сцена и задача" }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  expect((ui.getByLabelText("JSON документа") as HTMLTextAreaElement).value).toBe(JSON.stringify(edited));
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));

  expect(ui.queryByRole("alert")).toBeNull();
  const applied = onChange.mock.calls.at(-1)?.[0] as AdventureDocumentV2;
  expect(applied.adventure.transitions.some((transition) => transition.id === "t_refuse")).toBe(true);
  const appliedScene = applied.adventure.turns[1].nodes[0] as { approaches: Array<{ id: string }> };
  expect(appliedScene.approaches.some((candidate) => candidate.id === "ap_refuse")).toBe(true);
});

it("keeps invalid node JSON when switching scope and node, without formatting away duplicate keys", () => {
  const { container } = render(<AdventureGraphEditor document={sampleV2()} onChange={vi.fn()} />);
  const ui = within(container);
  const scene = ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i });
  fireEvent.click(scene);
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const duplicate = '{"approaches": [], "approaches": []}';
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: duplicate } });
  fireEvent.click(ui.getByRole("button", { name: "Форматировать JSON" }));
  expect(ui.getByRole("alert").textContent).toMatch(/повтор.*approaches/i);
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(duplicate);

  const incomplete = '{"approaches": [';
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: incomplete } });
  fireEvent.click(ui.getByRole("button", { name: "Документ целиком" }));
  fireEvent.click(ui.getByRole("button", { name: "Узел" }));
  fireEvent.click(ui.getAllByRole("button", { name: /^\[Финал\]/ })[0]);
  fireEvent.click(scene);
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(incomplete);
});

it("does not overwrite newer graph edits with a stale document draft", () => {
  const document = sampleV2();
  const onChange = vi.fn();
  const { container, rerender } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  fireEvent.click(ui.getByRole("button", { name: "Документ целиком" }));
  const raw = JSON.stringify({ ...document, world: { ...document.world, title: "Старый черновик" } });
  fireEvent.change(ui.getByLabelText("JSON документа"), { target: { value: raw } });
  rerender(<AdventureGraphEditor document={{ ...document, adventure: { ...document.adventure, title: "Новая правка" } }} onChange={onChange} />);
  expect((ui.getByLabelText("JSON документа") as HTMLTextAreaElement).value).toBe(raw);
  expect(ui.getByRole("button", { name: "Применить JSON" })).toHaveProperty("disabled", true);
  expect(ui.getByText(/Исходный JSON изменился/)).toBeTruthy();
  expect(onChange).not.toHaveBeenCalled();
});

it("keeps stale node draft text and blocks link checks until it is moved to the current JSON", () => {
  const document = sampleV2();
  const onChange = vi.fn();
  const { container, rerender } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const original = document.adventure.turns[1].nodes[0];
  const rawDraft = JSON.stringify({ ...original, title: "Старый черновик T" }, null, 2);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawDraft } });

  const freshNode = { ...original, title: "Свежая серверная ревизия B" };
  const freshDocument = {
    ...document,
    adventure: {
      ...document.adventure,
      turns: document.adventure.turns.map((turn, index) => index !== 1
        ? turn
        : { ...turn, nodes: [freshNode, ...turn.nodes.slice(1)] }),
    },
  };
  rerender(<AdventureGraphEditor document={freshDocument} onChange={onChange} />);
  expect(ui.getByText(/Исходный JSON изменился/)).toBeTruthy();

  const spy = vi.spyOn(authoring, "askAdventureAssistant");
  const check = ui.getByRole("button", { name: "Проверить связи" });
  expect(check).toHaveProperty("disabled", true);
  fireEvent.click(check);
  // Even if disabled CSS/attribute is bypassed, synchronous stale guard blocks network calls and writes.
  check.removeAttribute("disabled");
  fireEvent.click(check);
  const applyBtn = ui.getByRole("button", { name: "Применить JSON" });
  expect(applyBtn).toHaveProperty("disabled", true);
  applyBtn.removeAttribute("disabled");
  fireEvent.click(applyBtn);
  expect(spy).not.toHaveBeenCalled();
  expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
  // Черновик T сохраняется: автор переносит правку в актуальный JSON сам.
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawDraft);
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("allows recovery of the text draft of a node no longer in the graph", () => {
  const doc = sampleV2();
  const onChange = vi.fn();
  const raw = '{"title":"Черновик удалённого узла"';
  const { container } = render(<AdventureGraphEditor document={doc} onChange={vi.fn()} jsonDraftState={{
    drafts: { nodes: [{ id: "deleted_node", base: "{}", text: raw }] }, onChange,
  }} />);
  const ui = within(container);
  fireEvent.click(ui.getByText(/Черновики JSON отсутствующих узлов/));
  expect((ui.getByLabelText("Черновик JSON: deleted_node") as HTMLTextAreaElement).value).toBe(raw);
  fireEvent.click(ui.getByRole("button", { name: "Сбросить черновик deleted_node" }));
  expect(onChange).toHaveBeenCalledWith({ nodes: [] });
});

it("uses one unified assistant panel across tabs and nodes, reconciles active jsonDrafts, and preserves other node drafts", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const onDraftsChange = vi.fn();
  const otherDraftText = '{"id":"n2_end_a","kind":"ending","title":"Несохранённый финал"}';

  const original = document.adventure.turns[1].nodes[0];
  const broken = { ...original } as Record<string, unknown>;
  delete broken.title;
  const brokenText = JSON.stringify(broken);

  const candidateDoc: AdventureDocumentV2 = JSON.parse(JSON.stringify(document));
  candidateDoc.adventure.turns[1].nodes[0].title = "Исправленная сцена";

  let draftsState: { nodes: Array<{ id: string; base: string; text: string }>; document?: { base: string; text: string } } = {
    nodes: [{ id: "n2_end_a", base: JSON.stringify(document.adventure.turns[2].nodes[0], null, 2), text: otherDraftText }],
  };

  const spy = vi.spyOn(authoring, "proposeAdventureEdit").mockImplementation(async (req) => ({
    message: "Поправил заголовок и оставил заметки.",
    node_id: req.node_id,
    base_revision: 0,
    status: "proposal_ready",
    snapshot_token: "tok-unified-1",
    issues: [],
    proposal: {
      scope: "document",
      operations: [],
      preview: [
        {
          path: "adventure.turns[1].nodes[0].title",
          kind: "changed",
          before: null,
          after: "Исправленная сцена",
        },
      ],
      candidate_document: candidateDoc as unknown as Record<string, unknown>,
      remaining_issues: [
        { code: "warn_example", path: "adventure.transitions", message: "Осталась старая заметка." },
      ],
    },
  }));

  function Wrapper() {
    const [doc, setDoc] = useState(document);
    const [drafts, setDrafts] = useState(draftsState);
    return (
      <AdventureGraphEditor
        document={doc}
        historyDocId="doc-unified"
        jsonDraftState={{
          drafts,
          onChange: (next) => {
            draftsState = next;
            onDraftsChange(next);
            setDrafts(next);
          },
        }}
        onChange={(next) => {
          onChange(next);
          setDoc(next);
        }}
      />
    );
  }

  const { container } = render(<Wrapper />);
  const ui = within(container);

  // Old popup button is gone; unified button is present across tabs
  expect(ui.queryByRole("button", { name: "Обсудить узел" })).toBeNull();
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  const panel = ui.getByRole("region", { name: "Помощник ИИ" });
  expect(panel.textContent).toContain("Фокус: Сцена 1 · n1");

  // Switch to JSON tab, break JSON, click "Спросить ИИ, как исправить" -> same single panel receives request + workspace
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: brokenText } });
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(ui.getByRole("button", { name: "Спросить ИИ, как исправить" }));
  await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
  expect(spy.mock.calls[0][0]).toMatchObject({
    node_id: "n1",
    workspace: { scope: "node", editor_text: brokenText },
  });
  expect(await within(panel).findByText(/Поправил заголовок/)).toBeTruthy();
  expect(panel.textContent).toContain("весь документ");
  expect(panel.textContent).toContain("Осталась старая заметка.");

  // Switch tab and another node -> same single thread survives and focus updates; outline stays hidden
  expect(ui.queryByRole("heading", { name: "Узлы и стрелки" })).toBeNull();
  fireEvent.click(ui.getByRole("button", { name: "На весь экран" }));
  const cardsDialog = ui.getByRole("dialog", { name: "Карточки графа по ходам" });
  fireEvent.click(within(cardsDialog).getByText("n2_end_a", { exact: true }).closest("button")!);
  expect(panel.textContent).toContain("Фокус: Финал А · n2_end_a");
  expect(panel.textContent).toContain("Поправил заголовок");

  // Switching back to n1 after context changed stales the proposal
  fireEvent.click(within(panel).getAllByRole("button", { name: /Узел: Сцена 1 · n1/ })[0]);
  const staleApply = within(panel).getByRole("button", { name: "Применить" }) as HTMLButtonElement;
  expect(staleApply.disabled).toBe(true);
  expect(panel.textContent).toContain("Контекст изменился");
  fireEvent.click(staleApply);
  expect(onChange).not.toHaveBeenCalled();

  // Send a fresh request at current state and apply
  fireEvent.change(within(panel).getByLabelText("Сообщение помощнику ИИ"), {
    target: { value: "Почини заголовок сейчас" },
  });
  fireEvent.click(within(panel).getByRole("button", { name: "Спросить" }));
  await waitFor(() => expect(within(panel).getAllByRole("button", { name: "Применить" })).toHaveLength(2));
  const applyBtns = within(panel).getAllByRole("button", { name: "Применить" }) as HTMLButtonElement[];
  expect(applyBtns).toHaveLength(2);
  expect(applyBtns[0].disabled).toBe(true);
  expect(applyBtns[1].disabled).toBe(false);

  // Even if DOM disabled attribute is stripped on the stale button, sync guard blocks apply
  applyBtns[0].removeAttribute("disabled");
  fireEvent.click(applyBtns[0]);
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(applyBtns[1]);
  expect(onChange).toHaveBeenCalledTimes(1);
  expect((onChange.mock.calls[0][0] as AdventureDocumentV2).adventure.turns[1].nodes[0].title).toBe("Исправленная сцена");

  // Active node draft n1 was cleared, while n2_end_a draft was preserved
  expect(draftsState.nodes.some((d) => d.id === "n1")).toBe(false);
  expect(draftsState.nodes.find((d) => d.id === "n2_end_a")?.text).toBe(otherDraftText);
  // JSON editor now reflects applied candidate
  expect(JSON.parse((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).title).toBe("Исправленная сцена");

  // Second apply is locked
  expect(within(panel).getByText("Применено к документу")).toBeTruthy();
  expect(within(panel).getAllByRole("button", { name: "Применить" })).toHaveLength(1);
  spy.mockRestore();
});

it("invalidates proposals across batched text A → B → A, transition panel, source swap, and late reply while closed", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const sourceA = { kind: "project" as const, projectId: "p1", baseRevision: 2 };
  const sourceB = { kind: "project" as const, projectId: "p1", baseRevision: 3 };
  const candidateDoc: AdventureDocumentV2 = JSON.parse(JSON.stringify(document));
  candidateDoc.adventure.turns[1].nodes[0].title = "Новый заголовок";

  let resolveLate:
    | ((value: Awaited<ReturnType<typeof authoring.proposeAdventureEdit>>) => void)
    | undefined;
  const spy = vi.spyOn(authoring, "proposeAdventureEdit")
    .mockResolvedValueOnce({
      message: "Первое предложение.",
      node_id: "n1",
      base_revision: 2,
      status: "proposal_ready",
      snapshot_token: "tok-1",
      issues: [],
      proposal: {
        scope: "node",
        operations: [],
        preview: [{ path: "adventure.turns[1].nodes[0].title", kind: "changed", before: "Сцена 1", after: "Новый заголовок" }],
        candidate_document: candidateDoc as unknown as Record<string, unknown>,
        remaining_issues: [],
      },
    })
    .mockImplementationOnce(() => new Promise((resolve) => { resolveLate = resolve; }));

  const { container, rerender } = render(
    <AdventureGraphEditor document={document} onChange={onChange} assistantSource={sourceA} historyDocId="doc-stale" />,
  );
  const ui = within(container);

  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const original = document.adventure.turns[1].nodes[0];
  const textA = JSON.stringify({ ...original, title: "Черновик A" });
  const textB = JSON.stringify({ ...original, title: "Черновик B" });
  const textarea = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
  fireEvent.change(textarea, { target: { value: textA } });

  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  const panel = ui.getByRole("region", { name: "Помощник ИИ" });
  fireEvent.change(within(panel).getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Запрос 1" } });
  fireEvent.click(within(panel).getByRole("button", { name: "Спросить" }));
  await within(panel).findByText("Первое предложение.");

  // Batched text A -> B -> A stales proposal 1
  act(() => {
    fireEvent.change(textarea, { target: { value: textB } });
    fireEvent.change(textarea, { target: { value: textA } });
  });
  expect(within(panel).getByRole("button", { name: "Применить" })).toHaveProperty("disabled", true);

  // Start request 2, close panel, switch transition panel open/closed, resolve late reply while closed
  fireEvent.change(within(panel).getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Запрос 2" } });
  fireEvent.click(within(panel).getByRole("button", { name: "Спросить" }));
  await waitFor(() => expect(resolveLate).toBeTypeOf("function"));

  fireEvent.click(within(panel).getByRole("button", { name: "Закрыть помощника" }));
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();

  // Open transition panel and return, plus swap source A -> B -> A
  fireEvent.click(ui.getByRole("button", { name: /Проверка · успех → Финал А/i }));
  fireEvent.click(ui.getByRole("button", { name: /К узлу/ }));
  rerender(<AdventureGraphEditor document={document} onChange={onChange} assistantSource={sourceB} historyDocId="doc-stale" />);
  rerender(<AdventureGraphEditor document={document} onChange={onChange} assistantSource={sourceA} historyDocId="doc-stale" />);

  await act(async () => {
    resolveLate?.({
      message: "Запоздавший ответ.",
      node_id: "n1",
      base_revision: 2,
      status: "proposal_ready",
      snapshot_token: "tok-2",
      issues: [],
      proposal: {
        scope: "node",
        operations: [],
        preview: [{ path: "title", kind: "changed", before: "Черновик A", after: "Новый заголовок" }],
        candidate_document: candidateDoc as unknown as Record<string, unknown>,
        remaining_issues: [],
      },
    });
  });

  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  const reopened = ui.getByRole("region", { name: "Помощник ИИ" });
  expect(within(reopened).getByText("Запоздавший ответ.")).toBeTruthy();
  const buttons = within(reopened).getAllByRole("button", { name: "Применить" }) as HTMLButtonElement[];
  expect(buttons).toHaveLength(2);
  expect(buttons[0].disabled).toBe(true);
  expect(buttons[1].disabled).toBe(true);
  fireEvent.click(buttons[1]);
  expect(onChange).not.toHaveBeenCalled();

  // SignOut clears store
  act(() => useSession.getState().signOut());
  expect(Object.keys(useAdventureAssistantStore.getState().threads)).toHaveLength(0);
  expect(adventureAssistantThreadKey("anon", "doc-stale")).toBe("anon:doc-stale");
  spy.mockRestore();
});

it("displays editor validation errors after applying a server candidate with remaining issues and clears document draft", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const onDraftsChange = vi.fn();
  const candidateWithIssue: AdventureDocumentV2 = JSON.parse(JSON.stringify(document));
  // Remove transition t1_ok so editor shows graph validation error after apply
  candidateWithIssue.adventure.transitions = candidateWithIssue.adventure.transitions.filter(
    (t) => t.id !== "t1_ok",
  );
  const docDraftText = JSON.stringify(document, null, 2);

  const spy = vi.spyOn(authoring, "proposeAdventureEdit").mockResolvedValue({
    message: "Применяю частичное обновление.",
    node_id: "n1",
    base_revision: 0,
    status: "proposal_ready",
    snapshot_token: "tok-doc-1",
    issues: [],
    proposal: {
      scope: "document",
      operations: [],
      preview: [{ path: "adventure.transitions[id=t1_ok]", kind: "removed", before: { id: "t1_ok" }, after: null }],
      candidate_document: candidateWithIssue as unknown as Record<string, unknown>,
      remaining_issues: [{ code: "missing_transition", path: "adventure.turns[1].nodes[0]", message: "отсутствует переход" }],
    },
  });

  function DocWrapper() {
    const [doc, setDoc] = useState(document);
    const [drafts, setDrafts] = useState<{ nodes: Array<{ id: string; base: string; text: string }>; document?: { base: string; text: string } }>({
      nodes: [{ id: "n0", base: "{}", text: '{"id":"n0","title":"Другой узел"}' }],
      document: { base: docDraftText, text: `${docDraftText} ` },
    });
    return (
      <AdventureGraphEditor
        document={doc}
        jsonDraftState={{
          drafts,
          onChange: (next) => {
            onDraftsChange(next);
            setDrafts(next);
          },
        }}
        onChange={(next) => {
          onChange(next);
          setDoc(next);
        }}
      />
    );
  }

  const { container } = render(<DocWrapper />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  fireEvent.click(ui.getByRole("button", { name: "Документ целиком" }));
  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));

  const panel = ui.getByRole("region", { name: "Помощник ИИ" });
  fireEvent.change(within(panel).getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Обнови документ" } });
  fireEvent.click(within(panel).getByRole("button", { name: "Спросить" }));
  await within(panel).findByText("Применяю частичное обновление.");
  expect(spy.mock.calls[0][0].workspace).toEqual({ scope: "document", editor_text: `${docDraftText} ` });

  fireEvent.click(within(panel).getByRole("button", { name: "Применить" }));
  expect(onChange).toHaveBeenCalledTimes(1);
  // Document draft cleared, node n0 draft preserved
  expect(onDraftsChange).toHaveBeenLastCalledWith({
    nodes: [{ id: "n0", base: "{}", text: '{"id":"n0","title":"Другой узел"}' }],
  });
  // Editor's regular validation banner surfaces the missing transition
  expect(ui.getByText(/Ошибки графа/i)).toBeTruthy();
  spy.mockRestore();
});

it("manages assistant focus across first open, close, reopen, already-open click, and JSON help, and stales proposals on activeTab change", async () => {
  cleanup();
  resetAdventureAssistantStore();
  const document = sampleV2();
  const candidate: AdventureDocumentV2 = JSON.parse(JSON.stringify(document));
  candidate.adventure.turns[1].nodes[0].title = "Обновлённая сцена";
  const onChange = vi.fn();

  let resolveJsonReq:
    | ((value: Awaited<ReturnType<typeof authoring.proposeAdventureEdit>>) => void)
    | undefined;
  const spy = vi
    .spyOn(authoring, "proposeAdventureEdit")
    .mockResolvedValueOnce({
      message: "Предложение на вкладке Основные.",
      node_id: "n1",
      base_revision: 0,
      status: "proposal_ready",
      snapshot_token: "tok-tab-1",
      issues: [],
      proposal: {
        scope: "node",
        operations: [],
        preview: [{ path: "title", kind: "changed", before: "Сцена 1", after: "Обновлённая сцена" }],
        candidate_document: candidate as unknown as Record<string, unknown>,
        remaining_issues: [],
      },
    })
    .mockImplementationOnce(() => new Promise((resolve) => { resolveJsonReq = resolve; }));

  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} historyDocId="doc-focus" />);
  const ui = within(container);

  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  const triggerBtn = ui.getByRole("button", { name: "Помощник ИИ" });

  // First open focuses input
  fireEvent.click(triggerBtn);
  const panel = ui.getByRole("region", { name: "Помощник ИИ" });
  expect(window.document.activeElement).toBe(within(panel).getByLabelText("Сообщение помощнику ИИ"));

  // Close returns focus to trigger button
  fireEvent.click(within(panel).getByRole("button", { name: "Закрыть помощника" }));
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();
  expect(window.document.activeElement).toBe(triggerBtn);

  // Reopen focuses input again
  fireEvent.click(triggerBtn);
  let reopened = ui.getByRole("region", { name: "Помощник ИИ" });
  let input = within(reopened).getByLabelText("Сообщение помощнику ИИ") as HTMLTextAreaElement;
  expect(window.document.activeElement).toBe(input);

  // Clicking trigger while already open hides the panel and restores the outline/focus
  input.blur();
  expect(window.document.activeElement).not.toBe(input);
  fireEvent.click(triggerBtn);
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();
  expect(ui.getByRole("heading", { name: "Узлы и стрелки" })).toBeTruthy();
  expect(window.document.activeElement).toBe(triggerBtn);

  // Reopen again for the remaining stale-tab checks
  fireEvent.click(triggerBtn);
  reopened = ui.getByRole("region", { name: "Помощник ИИ" });
  input = within(reopened).getByLabelText("Сообщение помощнику ИИ") as HTMLTextAreaElement;
  expect(window.document.activeElement).toBe(input);

  // Proposal becomes stale when switching activeTab on the same node
  fireEvent.change(input, { target: { value: "Обнови название" } });
  fireEvent.click(within(reopened).getByRole("button", { name: "Спросить" }));
  await within(reopened).findByText("Предложение на вкладке Основные.");
  expect((within(reopened).getByRole("button", { name: "Применить" }) as HTMLButtonElement).disabled).toBe(false);

  fireEvent.click(ui.getByRole("tab", { name: /Подходы и выходы/ }));
  expect((within(reopened).getByRole("button", { name: "Применить" }) as HTMLButtonElement).disabled).toBe(true);
  expect(reopened.textContent).toContain("Контекст изменился");

  fireEvent.click(ui.getByRole("tab", { name: "Сцена и задача" }));
  expect((within(reopened).getByRole("button", { name: "Применить" }) as HTMLButtonElement).disabled).toBe(true);

  // Close, break JSON, click "Спросить ИИ, как исправить" -> opens panel and focuses heading (since input becomes disabled while pending)
  fireEvent.click(within(reopened).getByRole("button", { name: "Закрыть помощника" }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: "{broken" } });
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));
  fireEvent.click(ui.getByRole("button", { name: "Спросить ИИ, как исправить" }));

  const panelFromJson = ui.getByRole("region", { name: "Помощник ИИ" });
  await waitFor(() => expect(resolveJsonReq).toBeTypeOf("function"));
  expect(window.document.activeElement).toBe(within(panelFromJson).getByRole("heading", { name: "Помощник ИИ" }));

  await act(async () => {
    resolveJsonReq?.({
      message: "Исправление готово.",
      node_id: "n1",
      base_revision: 0,
      status: "answered",
      snapshot_token: "tok-tab-2",
      proposal: null,
      issues: [],
    });
  });
  await within(panelFromJson).findByText("Исправление готово.");
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("replaces the outline section with the AI assistant in the left column and restores outline state on close", () => {
  cleanup();
  resetAdventureAssistantStore();
  const document = sampleV2();
  // Leave n1 with a missing transition issue so "С ошибками" filter keeps n1 visible and hides n0
  document.adventure.transitions = document.adventure.transitions.filter((t) => t.id !== "t1_ok");

  const { container } = render(
    <AdventureGraphEditor document={document} onChange={vi.fn()} historyDocId="doc-left-col" />,
  );
  const ui = within(container);
  const inspector = ui.getByRole("region", { name: "Параметры выбранного элемента" });

  // 1. Closed state: "Узлы и стрелки" is in the left column, assistant panel is absent
  const initialOutlineHeading = ui.getByRole("heading", { name: "Узлы и стрелки" });
  expect(initialOutlineHeading).toBeTruthy();
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();
  const initialLeftCol = inspector.previousElementSibling as HTMLElement;
  expect(initialLeftCol).toBeTruthy();
  expect(initialLeftCol.contains(initialOutlineHeading)).toBe(true);

  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("button", { name: "С ошибками" }));
  expect(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i })).toBeTruthy();
  expect(ui.queryByRole("button", { name: /\[Завязка\] Старт/i })).toBeNull();

  // 2. Open assistant: "Узлы и стрелки" disappears; single assistant panel takes the left column
  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  expect(ui.queryByRole("heading", { name: "Узлы и стрелки" })).toBeNull();
  expect(ui.queryByRole("button", { name: "С ошибками" })).toBeNull();
  expect(ui.queryByRole("button", { name: /^Все \(/ })).toBeNull();
  expect(ui.queryByRole("button", { name: /\[Сцена\] Сцена 1/i })).toBeNull();

  const panels = ui.getAllByRole("region", { name: "Помощник ИИ" });
  expect(panels).toHaveLength(1);
  let panel = panels[0];
  expect(panel.parentElement).toBe(inspector.parentElement);
  expect(panel.nextElementSibling).toBe(inspector);
  expect(panel.className).toContain("lg:max-h-[75vh]");
  expect(panel.className).toContain("lg:overflow-y-auto");
  expect(within(panel).getByLabelText("Сообщение помощнику ИИ")).toBeTruthy();

  // Re-clicking trigger while already open closes the panel and returns the outline + focus
  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();
  expect(ui.getByRole("heading", { name: "Узлы и стрелки" })).toBeTruthy();
  expect(window.document.activeElement).toBe(ui.getByRole("button", { name: "Помощник ИИ" }));

  // Reopen before continuing with node switching
  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  panel = ui.getByRole("region", { name: "Помощник ИИ" });
  expect(panel.nextElementSibling).toBe(inspector);

  // 3. Switch node tab and select another node while open: assistant stays in left column
  fireEvent.click(ui.getByRole("tab", { name: /Подходы и выходы/ }));
  expect(ui.getByRole("region", { name: "Помощник ИИ" }).nextElementSibling).toBe(inspector);
  expect(ui.queryByRole("heading", { name: "Узлы и стрелки" })).toBeNull();

  fireEvent.click(ui.getByText("n0", { exact: true }).closest("button")!);
  expect(panel.textContent).toContain("Фокус: Старт · n0");
  expect(panel.nextElementSibling).toBe(inspector);
  expect(ui.queryByRole("heading", { name: "Узлы и стрелки" })).toBeNull();

  // 4. Close assistant: panel disappears, outline returns in left column with preserved filter and current node, focus returns
  fireEvent.click(within(panel).getByRole("button", { name: "Закрыть помощника" }));
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();
  expect(window.document.activeElement).toBe(ui.getByRole("button", { name: "Помощник ИИ" }));

  const restoredHeading = ui.getByRole("heading", { name: "Узлы и стрелки" });
  const restoredLeftCol = inspector.previousElementSibling as HTMLElement;
  expect(restoredLeftCol.contains(restoredHeading)).toBe(true);

  const errorsBtn = ui.getByRole("button", { name: "С ошибками" });
  expect(errorsBtn.className).toContain("border-bad");
  expect(ui.queryByRole("button", { name: /\[Завязка\] Старт/i })).toBeNull();

  fireEvent.click(ui.getByRole("button", { name: /^Все \(/ }));
  const n0OutlineBtn = ui.getByRole("button", { name: /\[Завязка\] Старт/i });
  expect(n0OutlineBtn.closest("li")?.className).toContain("ring-accent");
});

it("replaces the outline section with the AI assistant in preview mode using container height constraints", () => {
  cleanup();
  resetAdventureAssistantStore();
  const document = sampleV2();

  const { container } = render(
    <AdventureGraphEditor document={document} preview onChange={vi.fn()} historyDocId="doc-preview-col" />,
  );
  const ui = within(container);
  const inspector = ui.getByRole("region", { name: "Параметры выбранного элемента" });

  const initialLeftCol = inspector.previousElementSibling as HTMLElement;
  expect(initialLeftCol.contains(ui.getByRole("heading", { name: "Узлы и стрелки" }))).toBe(true);
  expect(initialLeftCol.className).toContain("@2xl:max-h-[75vh]");
  expect(initialLeftCol.className).toContain("@2xl:overflow-y-auto");
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();

  fireEvent.click(ui.getByRole("button", { name: "Помощник ИИ" }));
  expect(ui.queryByRole("heading", { name: "Узлы и стрелки" })).toBeNull();
  const panel = ui.getByRole("region", { name: "Помощник ИИ" });
  expect(panel.parentElement).toBe(inspector.parentElement);
  expect(panel.nextElementSibling).toBe(inspector);
  expect(panel.className).toContain("@2xl:max-h-[75vh]");
  expect(panel.className).toContain("@2xl:overflow-y-auto");

  fireEvent.click(within(panel).getByRole("button", { name: "Закрыть помощника" }));
  expect(ui.queryByRole("region", { name: "Помощник ИИ" })).toBeNull();
  expect(window.document.activeElement).toBe(ui.getByRole("button", { name: "Помощник ИИ" }));
  expect(
    (inspector.previousElementSibling as HTMLElement).contains(
      ui.getByRole("heading", { name: "Узлы и стрелки" }),
    ),
  ).toBe(true);
});



function graphEditReply(overrides: Partial<GraphEditReply> = {}): GraphEditReply {
  return {
    request_id: "req-graph",
    snapshot: "snap-graph",
    status: "analyzed",
    node_id: "n1",
    turn: 1,
    changes: [],
    dependencies: [],
    conflicts: [],
    questions: [],
    issues: [],
    operations: [],
    candidate_document: null,
    ...overrides,
  };
}

type TestGraphEditRequest =
  | { mode: "analyze"; text: string; request_id: string }
  | {
      mode: "manual";
      text: string;
      request_id: string;
      expected_snapshot: string;
      decisions: Array<Record<string, unknown>>;
    };

type AssistantReplyValue = Awaited<ReturnType<typeof authoring.askAdventureAssistant>>;

function graphEditOf(
  body: Parameters<typeof authoring.askAdventureAssistant>[0],
): TestGraphEditRequest | undefined {
  return body.graph_edit as unknown as TestGraphEditRequest | undefined;
}

function assistantGraphReply(graphEdit: GraphEditReply) {
  return {
    message: "Анализ связей выполнен.",
    node_id: graphEdit.node_id,
    request_id: graphEdit.request_id,
    base_revision: 0,
    graph_edit: graphEdit,
  };
}

function respondToGraphRequest(graphEdit: GraphEditReply) {
  return async (body: Parameters<typeof authoring.askAdventureAssistant>[0]) => {
    const request = graphEditOf(body);
    if (!request) throw new Error("Expected a graph analysis request");
    return {
      ...assistantGraphReply({
        ...graphEdit,
        request_id: request.request_id,
        node_id: body.node_id,
        ...(request.mode === "manual" ? { snapshot: request.expected_snapshot } : {}),
      }),
      base_revision: body.source.kind === "preview" ? 0 : body.source.base_revision,
    } as unknown as AssistantReplyValue;
  };
}

function missingTransitionConflict(overrides: Partial<GraphEditConflict> = {}): GraphEditConflict {
  return {
    code: "missing_transition",
    key: "scene:n1:approach:ap_refuse_help:success",
    path: "adventure.turns[1].nodes[0]",
    message: "Для способа «ap_refuse_help» в сцене «n1» нужен переход для исхода «success».",
    action: "add_transition",
    entity: { node_id: "n1", approach_id: "ap_refuse_help", outcome: "success" },
    details: { approach_id: "ap_refuse_help", outcome: "success", required: true },
    allowed: {
      actions: [
        { node_id: "n1", approach_id: "ap_refuse_help", outcomes: ["success"], has_check: false, difficulty: null },
      ],
      outcomes: ["success"],
      targets: [
        { node_id: "n2_end_a", turn: 2, kind: "ending" },
        { node_id: "n2_end_b", turn: 2, kind: "ending" },
      ],
    },
    ...overrides,
  };
}

function refuseApproach(): ApproachV2 {
  return {
    id: "ap_refuse_help",
    title: "Отказаться помогать",
    description: "Отказ",
    location_ids: ["loc_a"],
    requires: { mode: "all", predicates: [] },
    on_success: [],
    on_failure: [],
  };
}

function rawWithRefuseApproach(document: AdventureDocumentV2): string {
  const original = document.adventure.turns[1].nodes[0];
  if (original.kind !== "scene") throw new Error("Expected scene fixture");
  return JSON.stringify({ ...original, approaches: [...original.approaches, refuseApproach()] }, null, 2);
}

function candidateDocument(
  document: AdventureDocumentV2,
  options: { transitionId?: string; targetId?: string; newEnding?: boolean } = {},
): AdventureDocumentV2 {
  const { transitionId = "t_ap_refuse_help_success", targetId = "n2_end_a", newEnding = false } = options;
  const candidate = JSON.parse(JSON.stringify(document)) as AdventureDocumentV2;
  const scene = candidate.adventure.turns[1].nodes[0];
  if (scene.kind !== "scene") throw new Error("Expected scene fixture");
  scene.approaches = [...scene.approaches, refuseApproach()];
  if (newEnding) {
    const turn = candidate.adventure.turns.find((item) => item.number === 2);
    if (!turn) throw new Error("Expected turn 2 fixture");
    turn.nodes.push({
      id: targetId,
      kind: "ending",
      title: "Отказ",
      description: "Корвус уходит",
      branch_id: "br_a",
    });
  }
  candidate.adventure.transitions.push({
    id: transitionId,
    from_node_id: "n1",
    to_node_id: targetId,
    trigger: { kind: "approach", approach_id: "ap_refuse_help", outcome: "success" },
  });
  return candidate;
}

function manualPreview(
  transitionId = "t_ap_refuse_help_success",
  targetId = "n2_end_a",
): GraphEditPreview {
  return {
    author: [{
      path: "adventure.turns[1].nodes[0].approaches[id=ap_refuse_help]",
      kind: "added",
      before: null,
      after: { id: "ap_refuse_help", title: "Отказаться помогать" },
    }],
    links: [{
      path: `adventure.transitions[id=${transitionId}]`,
      entity_id: transitionId,
      kind: "added",
      before: null,
      after: { id: transitionId, to_node_id: targetId },
    }],
    total: [{
      path: `adventure.transitions[id=${transitionId}]`,
      entity_id: transitionId,
      kind: "added",
      before: null,
      after: { id: transitionId, to_node_id: targetId },
    }],
  };
}

function analyzeConflictResponse(conflicts: GraphEditConflict[], snapshot = "snap-manual-1") {
  return respondToGraphRequest(
    graphEditReply({
      status: "needs_clarification",
      snapshot,
      conflicts,
    }),
  );
}

function manualReply(
  body: Parameters<typeof authoring.askAdventureAssistant>[0],
  candidate: AdventureDocumentV2,
  preview: GraphEditPreview,
  options: {
    graphOverrides?: Partial<GraphEditReply>;
    topRequestId?: string;
    topNodeId?: string;
  } = {},
): AssistantReplyValue {
  const request = graphEditOf(body);
  if (request?.mode !== "manual") throw new Error("Expected manual graph request");
  return {
    message: "Решения проверены.",
    node_id: options.topNodeId ?? body.node_id,
    request_id: options.topRequestId ?? request.request_id,
    base_revision: 0,
    graph_edit: graphEditReply({
      status: "ready",
      request_id: request.request_id,
      node_id: body.node_id,
      snapshot: request.expected_snapshot,
      conflicts: [],
      questions: [],
      issues: [],
      operations: [],
      candidate_document: candidate as unknown as Record<string, unknown>,
      preview,
      ...options.graphOverrides,
    }),
  } as unknown as AssistantReplyValue;
}

function idMismatchConflict(overrides: Record<string, unknown> = {}) {
  return {
    code: "node_id_mismatch",
    key: "node:n1:id",
    path: "id",
    message:
      "Выбранный узел имеет id «n1», а в тексте указан id «turn_01_corvus_terms». " +
      "Используйте ID выбранного узла только по явному действию автора.",
    action: "use_selected_node_id",
    entity: {
      selected_node_id: "n1",
      proposed_node_id: "turn_01_corvus_terms",
    },
    details: {
      selected_node_id: "n1",
      proposed_node_id: "turn_01_corvus_terms",
    },
    allowed: { actions: [], outcomes: [], targets: [] },
    ...overrides,
  };
}

it("checks scene links with exact text and source, shows ids/turn/dependencies, and never changes document", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const source = { kind: "project" as const, projectId: "p1", baseRevision: 3 };
  const { container } = render(
    <AdventureGraphEditor document={document} onChange={onChange} assistantSource={source} />,
  );
  const ui = within(container);

  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const original = document.adventure.turns[1].nodes[0];
  const raw = JSON.stringify({ ...original, title: "Новая сцена" }, null, 3);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });

  const dependencies: GraphEditDependency[] = [
    {
      key: "transition:t1_ok",
      kind: "outgoing_transition",
      status: "changed",
      node_id: "n1",
      approach_id: "ap_check",
      path: "adventure.transitions[1]",
      details: {
        transition_id: "t1_ok",
        from_node_id: "n1",
        to_node_id: "n2_end_a",
        approach_id: "ap_check",
        outcome: "success",
      },
    },
    {
      key: "clue:clue_1:source:n1:ap_check",
      kind: "clue_source",
      status: "missing",
      node_id: "n1",
      approach_id: "ap_check",
      path: "adventure.clues[0].sources[0].approach_id",
      details: {
        clue_id: "clue_1",
        node_id: "n1",
        approach_id: "ap_check",
        outcomes_with_reveal_before: ["success"],
        outcomes_with_reveal_after: [],
      },
    },
    {
      key: "clue:clue_1:effect:n1:ap_check:failure",
      kind: "clue_effect",
      status: "changed",
      node_id: "n1",
      approach_id: "ap_check",
      path: null,
      details: {
        clue_id: "clue_1",
        node_id: "n1",
        approach_id: "ap_check",
        outcome: "failure",
        effect_kind: "reveal_clue",
        present_before: true,
        present_after: false,
      },
    },
    {
      key: "task:t_1:route:r_1:step:n1:ap_check",
      kind: "route_step",
      status: "missing",
      node_id: "n1",
      approach_id: "ap_check",
      path: "adventure.tasks[0].routes[0].steps[0].approach_id",
      details: { task_id: "t_1", route_id: "r_1", node_id: "n1", approach_id: "ap_check" },
    },
    {
      key: "retry:n1:ap_retry->n1:ap_check",
      kind: "retry_reference",
      status: "changed",
      node_id: "n1",
      approach_id: "ap_check",
      path: "adventure.turns[1].nodes[0].approaches[0].retry_of",
      details: {
        retry_node_id: "n1",
        retry_approach_id: "ap_retry",
        source_node_id: "n1",
        source_approach_id: "ap_check",
        retry_difficulty: 13,
        source_difficulty: 11,
        failure_link: true,
      },
    },
  ];
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
      respondToGraphRequest(
      graphEditReply({
        status: "analyzed",
        changes: [
          {
            kind: "node_field_changed",
            key: "scene:n1:field:title",
            path: "title",
            node_id: "n1",
            approach_id: null,
            fields: ["title"],
            details: { field: "title" },
          },
        ],
        dependencies,
      }),
    ),
  );

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
  const body = spy.mock.calls[0][0];
  expect(body).toMatchObject({
    node_id: "n1",
    history: [],
    graph_edit: { mode: "analyze", text: raw, request_id: expect.any(String) },
  });
  expect(typeof body.message).toBe("string");
  expect(body.message.length).toBeGreaterThan(0);
  expect("json_fix" in body).toBe(false);
  expect(body.source).toMatchObject({ kind: "project", project_id: "p1", base_revision: 3 });
  expect(body.source.document).toBe(document);
  expect(body.graph_edit?.request_id).toBeTruthy();

  const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
  expect(panel.textContent).toContain("n1");
  expect(panel.textContent).toContain("Ход 1");
  expect(panel.textContent).toContain("Связи проверены");
  expect(panel.textContent).toContain("Изменено поле узла");
  expect(panel.textContent).toContain("title");
  expect(panel.textContent).toContain("Исходящий переход");
  expect(panel.textContent).toContain("transition:t1_ok");
  expect(panel.textContent).toContain("n2_end_a");
  expect(panel.textContent).toContain("Источник улики");
  expect(panel.textContent).toContain("clue_1");
  expect(panel.textContent).toContain("Эффект улики");
  expect(panel.textContent).toContain("reveal_clue");
  expect(panel.textContent).toContain("Шаг маршрута");
  expect(panel.textContent).toContain("task:t_1:route:r_1:step:n1:ap_check");
  expect(panel.textContent).toContain("Повтор");
  expect(panel.textContent).toContain("ap_retry");
  expect(panel.textContent).toContain("adventure.clues[0].sources[0].approach_id");
  expect(ui.getByRole("status").textContent).toContain("Связи проверены");
  expect(onChange).not.toHaveBeenCalled();
  expect(document.adventure.turns[1].nodes[0].title).toBe("Сцена 1");
  spy.mockRestore();
});

it("keeps exact raw text when checking links after a failed node apply and labels syntax errors", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const raw = '{"id": "n1", "kind": "scene",';
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
  fireEvent.click(ui.getByRole("button", { name: "Применить JSON" }));
  expect(ui.getByRole("alert").textContent).toMatch(/Некорректный JSON/);
  expect(onChange).not.toHaveBeenCalled();

  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
      respondToGraphRequest(
      graphEditReply({
        status: "validation_failed",
        issues: [
          {
            code: "text_syntax",
            key: "text:syntax",
            path: "(корень)",
            message: "Некорректный JSON: Проверьте синтаксис.",
            action: "fix_node_text",
            related: true,
            details: {},
          },
        ],
      }),
    ),
  );

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
  expect(spy.mock.calls[0][0].graph_edit?.text).toBe(raw);
  const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
  expect(panel.textContent).toContain("Ошибки проверки");
  expect(panel.textContent).toContain("Синтаксическая ошибка");
  expect(panel.textContent).toContain("Некорректный JSON: Проверьте синтаксис.");
  expect(panel.textContent).toContain("(корень)");
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("changes only top-level id by explicit click, preserving nested ids and noncanonical formatting", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const raw = `{
  "approaches": [ { "id": "ap_check", "title": "Проверка" } ],
  "kind" :  "scene",
  "id"   : "turn_01_corvus_terms",
  "title":"Сцена 1"
}`;
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });

  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
      respondToGraphRequest(
      graphEditReply({
        status: "validation_failed",
        conflicts: [idMismatchConflict()],
      }),
    ),
  );

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
  expect(panel.textContent).toContain("turn_01_corvus_terms");
  expect(panel.textContent).toContain("n1");
  const useId = ui.getByRole("button", { name: "Использовать ID выбранного узла" });
  const editor = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
  useId.focus();
  fireEvent.click(useId);
  expect(editor.value).toBe(raw.replace('"turn_01_corvus_terms"', '"n1"'));
  expect(editor.ownerDocument.activeElement).toBe(editor);
  expect(onChange).not.toHaveBeenCalled();
  expect(ui.queryByRole("button", { name: "Использовать ID выбранного узла" })).toBeNull();
  spy.mockRestore();
});

it("does not offer the selected id action when kind mismatches even if the server reports id first", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const raw = '{"kind":"ending","id":"turn_01_corvus_terms","approaches":[{"id":"ap_check"}]}';
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
      respondToGraphRequest(
      graphEditReply({
        status: "validation_failed",
        conflicts: [idMismatchConflict()],
      }),
    ),
  );

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
  expect(panel.textContent).toContain("Тип узла");
  expect(panel.textContent).toContain("Документ целиком");
  expect(ui.queryByRole("button", { name: "Использовать ID выбранного узла" })).toBeNull();
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it.each(["request_id", "node_id"] as const)(
  "rejects a link check response with a foreign %s before offering an id rewrite",
  async (wrongField) => {
    const document = sampleV2();
    const onChange = vi.fn();
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = within(container);
    fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
    const raw = '{"id":"turn_01_corvus_terms","kind":"scene"}';
    const editor = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: raw } });

    const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
      const foreign = wrongField === "request_id" ? "another-request" : "n2_end_a";
      return {
        ...assistantGraphReply(graphEditReply({
          status: "validation_failed",
          conflicts: [idMismatchConflict()],
          request_id: body.graph_edit?.request_id,
          [wrongField]: foreign,
        })),
        node_id: body.node_id,
      };
    });
    try {
      fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
      await waitFor(() => expect(ui.queryByText("Проверяем связи…")).toBeNull());
      expect(ui.queryByRole("button", { name: "Использовать ID выбранного узла" })).toBeNull();
      expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
      expect(ui.getByRole("alert").textContent).toContain("не соответствует запросу");
      expect(editor.value).toBe(raw);
      expect(onChange).not.toHaveBeenCalled();
    } finally {
      spy.mockRestore();
    }
  },
);

it("ignores a stale link check after text A → B → A", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const original = document.adventure.turns[1].nodes[0];
  const rawA = JSON.stringify({ ...original, id: "turn_01_corvus_terms", title: "A" }, null, 2);
  const rawB = JSON.stringify({ ...original, id: "turn_01_corvus_terms", title: "B" }, null, 2);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawA } });

  let resolveReply:
    | ((value: Awaited<ReturnType<typeof authoring.askAdventureAssistant>>) => void)
    | undefined;
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
    () => new Promise((resolve) => { resolveReply = resolve; }),
  );
  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  await waitFor(() => expect(resolveReply).toBeTypeOf("function"));

  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawB } });
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawA } });
  await act(async () => {
    resolveReply?.(await respondToGraphRequest(
      graphEditReply({ status: "validation_failed", conflicts: [idMismatchConflict()] }),
    )(spy.mock.calls[0][0]));
  });
  expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
  expect(ui.queryByRole("button", { name: "Использовать ID выбранного узла" })).toBeNull();
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawA);
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("invalidates a delayed link check when the transition panel unmounts the JSON editor", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const original = document.adventure.turns[1].nodes[0];
  const raw = JSON.stringify({ ...original, id: "turn_01_corvus_terms" }, null, 2);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });

  let resolveReply:
    | ((value: Awaited<ReturnType<typeof authoring.askAdventureAssistant>>) => void)
    | undefined;
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
    () => new Promise((resolve) => { resolveReply = resolve; }),
  );
  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  await waitFor(() => expect(resolveReply).toBeTypeOf("function"));

  // Панель перехода заменяет инспектор узла: редактор JSON размонтирован.
  fireEvent.click(ui.getByRole("button", { name: /Проверка · успех → Финал А/i }));
  expect(ui.getByRole("heading", { name: "Параметры стрелки" })).toBeTruthy();
  await act(async () => {
    resolveReply?.(await respondToGraphRequest(
      graphEditReply({ status: "validation_failed", conflicts: [idMismatchConflict()] }),
    )(spy.mock.calls[0][0]));
  });
  expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
  fireEvent.click(ui.getByRole("button", { name: /К узлу/ }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
  expect(ui.queryByRole("button", { name: "Использовать ID выбранного узла" })).toBeNull();
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("invalidates a link check after source A → B → A while the editor stays mounted", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const sourceA = { kind: "project" as const, projectId: "p1", baseRevision: 1 };
  const sourceB = { kind: "project" as const, projectId: "p1", baseRevision: 2 };
  const { container, rerender } = render(
    <AdventureGraphEditor document={document} onChange={onChange} assistantSource={sourceA} />,
  );
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const original = document.adventure.turns[1].nodes[0];
  const raw = JSON.stringify({ ...original, id: "turn_01_corvus_terms" }, null, 2);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });

  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
      respondToGraphRequest(
      graphEditReply({ status: "validation_failed", conflicts: [idMismatchConflict()] }),
    ),
  );
  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
  expect(panel).toBeTruthy();

  rerender(<AdventureGraphEditor document={document} onChange={onChange} assistantSource={sourceB} />);
  rerender(<AdventureGraphEditor document={document} onChange={onChange} assistantSource={sourceA} />);
  expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
  expect(ui.queryByRole("button", { name: "Использовать ID выбранного узла" })).toBeNull();
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("shows transport errors and 409 revision conflicts inline while keeping the exact draft text", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const raw = JSON.stringify({ ...document.adventure.turns[1].nodes[0], id: "turn_01_corvus_terms" }, null, 2);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });

  const spy = vi.spyOn(authoring, "askAdventureAssistant")
    .mockRejectedValueOnce(new TypeError("Failed to fetch"))
    .mockRejectedValueOnce(new ApiError("Черновик уже изменился (сохранена ревизия 5).", 409));

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  let alert = await ui.findByRole("alert");
  expect(alert.textContent).toMatch(/Не удалось связаться с сервером/);
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(ui.getByRole("alert").textContent).toMatch(/Ревизия устарела/));
  alert = ui.getByRole("alert");
  expect(alert.textContent).toContain("Черновик уже изменился (сохранена ревизия 5).");
  expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
  expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

it("shows conflicts, allowed actions/targets and separates old unrelated validation errors", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const onChange = vi.fn();
  const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  const raw = JSON.stringify(document.adventure.turns[1].nodes[0], null, 2);
  fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });

  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(
      respondToGraphRequest(
      graphEditReply({
        status: "needs_clarification",
        conflicts: [
          {
            code: "missing_transition",
            key: "scene:n1:approach:ap_new:success",
            path: "adventure.turns[1].nodes[0]",
            message: "Для способа «ap_new» в сцене «n1» нужен переход для исхода «success».",
            action: "add_transition",
            entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
            details: {},
            allowed: { outcomes: ["success"] },
            option_group: "og:shared",
          },
          {
            code: "missing_transition",
            key: "scene:n1:approach:ap_other:failure",
            message: "Для другого способа нужен переход при провале.",
            action: "add_transition",
            allowed: { outcomes: ["failure"] },
            option_group: "og:shared",
          },
        ],
        option_groups: {
          "og:shared": {
            actions: [{ node_id: "n1", approach_id: "ap_new", outcomes: ["success", "failure"] }],
            targets: [{ node_id: "n2_end_a", turn: 2, kind: "ending" }],
          },
        },
        issues: [
          {
            code: "validation",
            key: "validation:id:title",
            path: "title",
            message: "Новая ошибка по правке.",
            action: "fix_validation",
            related: true,
            details: { baseline: false },
          },
          {
            code: "validation",
            key: "validation:baseline:transitions",
            path: "adventure.transitions[0].to_node_id",
            message: "Старая посторонняя ошибка.",
            action: "fix_validation",
            related: false,
            details: { baseline: true },
          },
        ],
      }),
    ),
  );

  fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
  const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
  expect(panel.textContent).toContain("Нужны уточнения");
  expect(panel.textContent).toContain("Для способа «ap_new» в сцене «n1» нужен переход для исхода «success».");
  expect(panel.textContent).toContain("scene:n1:approach:ap_new:success");
  expect(panel.textContent).toContain("adventure.turns[1].nodes[0]");
  expect(panel.textContent).toContain("Добавить переход");
  const options = within(panel).getAllByRole("link", { name: "Смотреть способы и цели · набор 1" });
  expect(options).toHaveLength(2);
  const groupHref = options[0].getAttribute("href");
  expect(groupHref).toMatch(/^#/);
  expect(options[1].getAttribute("href")).toBe(groupHref);
  const group = panel.ownerDocument.getElementById(groupHref!.slice(1))!;
  expect(panel.contains(group)).toBe(true);
  expect(group.textContent).toBe("Набор 1");
  expect(within(panel).getAllByText("Допустимые цели: n2_end_a")).toHaveLength(1);
  expect(within(panel).getAllByText("Допустимые действия: ap_new (узел n1)")).toHaveLength(1);
  expect(within(panel).getByText("Допустимые исходы: success")).toBeDefined();
  expect(within(panel).getByText("Допустимые исходы: failure")).toBeDefined();
  expect(panel.textContent).toContain("Ошибки по правке");
  expect(panel.textContent).toContain("Новая ошибка по правке.");
  expect(panel.textContent).toContain("Старые посторонние ошибки");
  expect(panel.textContent).toContain("Старая посторонняя ошибка.");
  expect(onChange).not.toHaveBeenCalled();
  spy.mockRestore();
});

function openJsonNodeEditor(
  container: HTMLElement,
  nodeName: RegExp = /\[Сцена\] Сцена 1/i,
) {
  const ui = within(container);
  fireEvent.click(ui.getByRole("button", { name: nodeName }));
  fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
  return ui;
}

it("stages a manual transition with a new ending and applies the ready candidate once", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const original = document.adventure.turns[1].nodes[0];
  const raw = rawWithRefuseApproach(document);
  const otherNode = document.adventure.turns[2].nodes[0];
  const otherDraft = {
    id: "n2_end_a",
    base: JSON.stringify(otherNode, null, 2),
    text: JSON.stringify({ ...otherNode, title: "Финал А черновик" }, null, 2),
  };
  const drafts = {
    nodes: [{ id: "n1", base: JSON.stringify(original, null, 2), text: raw }, otherDraft],
  };
  const onDraftsChange = vi.fn();
  const onChange = vi.fn();
  const candidate = candidateDocument(document, { targetId: "ending_refuse", newEnding: true });
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") {
      return manualReply(body, candidate, manualPreview("t_ap_refuse_help_success", "ending_refuse"));
    }
    return analyzeConflictResponse([missingTransitionConflict()])(body);
  });
  try {
    const { container } = render(
      <AdventureGraphEditor
        document={document}
        onChange={onChange}
        jsonDraftState={{ drafts, onChange: onDraftsChange }}
      />,
    );
    const ui = openJsonNodeEditor(container);
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);

    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    expect((within(panel).getByLabelText("ID перехода") as HTMLInputElement).value).toBe(
      "t_ap_refuse_help_success",
    );
    expect((within(panel).getByLabelText("Цель") as HTMLSelectElement).value).toBe("n2_end_a");

    fireEvent.change(within(panel).getByLabelText("Цель"), { target: { value: "__new_ending__" } });
    fireEvent.change(within(panel).getByLabelText("ID нового финала"), {
      target: { value: "ending_refuse" },
    });
    fireEvent.change(within(panel).getByLabelText("Название нового финала"), {
      target: { value: "Отказ" },
    });
    fireEvent.change(within(panel).getByLabelText("Описание нового финала"), {
      target: { value: "Корвус уходит" },
    });
    fireEvent.change(within(panel).getByLabelText("Ветка нового финала"), {
      target: { value: "br_a" },
    });
    const manualButton = within(panel).getByRole("button", { name: "Проверить и показать изменения" });
    expect(manualButton).toHaveProperty("disabled", false);
    fireEvent.click(manualButton);
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));

    const analyzeBody = spy.mock.calls[0][0];
    const manualBody = spy.mock.calls[1][0];
    expect(graphEditOf(analyzeBody)).toMatchObject({ mode: "analyze", text: raw });
    expect(manualBody.node_id).toBe("n1");
    expect(manualBody.source).toMatchObject({ kind: "preview", document });
    expect(graphEditOf(manualBody)).toEqual({
      mode: "manual",
      request_id: expect.any(String),
      text: raw,
      expected_snapshot: "snap-manual-1",
      decisions: [{
        kind: "add_transition",
        conflict_key: "scene:n1:approach:ap_refuse_help:success",
        transition_id: "t_ap_refuse_help_success",
        target: {
          kind: "new_ending",
          node_id: "ending_refuse",
          title: "Отказ",
          description: "Корвус уходит",
          branch_id: "br_a",
        },
      }],
    });

    const preview = await ui.findByRole("region", { name: "Предпросмотр правки графа" });
    expect(preview.textContent).toContain("Ваша правка");
    expect(preview.textContent).toContain("Изменения связей");
    expect(preview.textContent).toContain("Общий итог");
    expect(preview.textContent).toContain("ending_refuse");
    expect(ui.getByRole("tab", { name: "JSON" }).getAttribute("aria-selected")).toBe("true");
    expect(onChange).not.toHaveBeenCalled();
    expect(onDraftsChange).not.toHaveBeenCalled();

    const editor = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
    const apply = within(preview).getByRole("button", { name: "Применить всё" });
    apply.focus();
    fireEvent.click(apply);
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange.mock.calls[0][0]).toEqual(candidate);
    expect(onDraftsChange).toHaveBeenCalledTimes(1);
    expect(onDraftsChange).toHaveBeenCalledWith({ nodes: [otherDraft] });
    expect(editor.value).toBe(raw);
    expect(ui.getByRole("tab", { name: "JSON" }).getAttribute("aria-selected")).toBe("true");
    expect(editor.ownerDocument.activeElement).toBe(editor);
    fireEvent.click(apply);
    expect(onChange).toHaveBeenCalledTimes(1);
  } finally {
    spy.mockRestore();
  }
});

it("invalidates a ready manual candidate when an answer changes", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const raw = rawWithRefuseApproach(document);
  const onChange = vi.fn();
  const candidate = candidateDocument(document);
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") return manualReply(body, candidate, manualPreview());
    return analyzeConflictResponse([missingTransitionConflict()])(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    await ui.findByRole("region", { name: "Предпросмотр правки графа" });

    fireEvent.change(within(panel).getByLabelText("Цель"), { target: { value: "n2_end_b" } });
    expect(ui.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
    expect(ui.queryByRole("button", { name: "Применить всё" })).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
  } finally {
    spy.mockRestore();
  }
});

it("blocks manual apply while a whole-document draft is open and offers the document tab", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const original = document.adventure.turns[1].nodes[0];
  const raw = rawWithRefuseApproach(document);
  const drafts = {
    nodes: [{ id: "n1", base: JSON.stringify(original, null, 2), text: raw }],
    document: {
      base: JSON.stringify(document, null, 2),
      text: JSON.stringify({ ...document, world: { ...document.world, title: "Черновик документа" } }, null, 2),
    },
  };
  const onDraftsChange = vi.fn();
  const onChange = vi.fn();
  const candidate = candidateDocument(document);
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") return manualReply(body, candidate, manualPreview());
    return analyzeConflictResponse([missingTransitionConflict()])(body);
  });
  try {
    const { container } = render(
      <AdventureGraphEditor
        document={document}
        onChange={onChange}
        jsonDraftState={{ drafts, onChange: onDraftsChange }}
      />,
    );
    const ui = openJsonNodeEditor(container);
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    const preview = await ui.findByRole("region", { name: "Предпросмотр правки графа" });
    expect(within(preview).getByRole("status").textContent).toContain("Открыт черновик документа");
    const apply = within(preview).getByRole("button", { name: "Применить всё" });
    expect(apply.getAttribute("title")).toContain("черновик документа");
    fireEvent.click(apply);
    expect(onChange).not.toHaveBeenCalled();
    expect(onDraftsChange).not.toHaveBeenCalled();

    fireEvent.click(ui.getByRole("button", { name: "Открыть «Документ целиком»" }));
    expect(ui.getByLabelText("JSON документа")).toBeTruthy();
    expect(ui.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
  } finally {
    spy.mockRestore();
  }
});

it.each(["top_request_id", "graph_request_id", "snapshot", "graph_node_id"] as const)(
  "rejects a manual reply with a foreign %s and offers nothing",
  async (foreignField) => {
    resetAdventureAssistantStore();
    const document = sampleV2();
    const raw = rawWithRefuseApproach(document);
    const onChange = vi.fn();
    const candidate = candidateDocument(document);
    const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
      const request = graphEditOf(body);
      if (request?.mode === "manual") {
        const options =
          foreignField === "top_request_id"
            ? { topRequestId: "foreign-request" }
            : foreignField === "graph_request_id"
              ? { graphOverrides: { request_id: "foreign-request" } }
              : foreignField === "snapshot"
                ? { graphOverrides: { snapshot: "foreign-snapshot" } }
                : { graphOverrides: { node_id: "n2_end_a" } };
        return manualReply(body, candidate, manualPreview(), options);
      }
      return analyzeConflictResponse([missingTransitionConflict()])(body);
    });
    try {
      const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
      const ui = openJsonNodeEditor(container);
      fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
      fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
      const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
      fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
      await waitFor(() => expect(ui.getByRole("alert").textContent).toMatch(/не соответствует запросу/i));
      expect(ui.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
      expect(ui.queryByRole("button", { name: "Применить всё" })).toBeNull();
      expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
      expect(onChange).not.toHaveBeenCalled();
    } finally {
      spy.mockRestore();
    }
  },
);

it("invalidates a ready manual proposal after text A → B → A", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const rawA = rawWithRefuseApproach(document);
  const rawB = rawA.replace('"Сцена 1"', '"Сцена 1 (Б)"');
  const onChange = vi.fn();
  const candidate = candidateDocument(document);
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") return manualReply(body, candidate, manualPreview());
    return analyzeConflictResponse([missingTransitionConflict()])(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawA } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    await ui.findByRole("region", { name: "Предпросмотр правки графа" });

    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawB } });
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: rawA } });
    expect(ui.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
    expect(ui.queryByRole("button", { name: "Применить всё" })).toBeNull();
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawA);
    expect(onChange).not.toHaveBeenCalled();
  } finally {
    spy.mockRestore();
  }
});

it("uses compact analyze option_groups in the manual form, sends a typed decision, and shows ready preview", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const raw = rawWithRefuseApproach(document);
  const onChange = vi.fn();
  const candidate = candidateDocument(document, { targetId: "n2_end_b" });
  const compactConflict: GraphEditConflict = {
    code: "transition_missing_action",
    key: "scene:n1:transition:t1_ok:ap_old",
    path: "adventure.transitions[1]",
    message: "Переход «t1_ok» ссылается на удалённый способ «ap_old».",
    action: "rebind_transition",
    entity: {
      node_id: "n1",
      transition_id: "t1_ok",
      approach_id: "ap_old",
      outcome: "success",
      to_node_id: "n2_end_a",
    },
    details: {},
    allowed: { outcomes: ["success", "failure"] },
    option_group: "og:scene",
  };
  const outgoingDep: GraphEditDependency = {
    key: "transition:t1_ok",
    kind: "outgoing_transition",
    status: "changed",
    node_id: "n1",
    approach_id: "ap_old",
    details: {
      transition_id: "t1_ok",
      from_node_id: "n1",
      to_node_id: "n2_end_a",
      trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
    },
  };
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") {
      return manualReply(body, candidate, manualPreview("t1_ok", "n2_end_b"));
    }
    return respondToGraphRequest(
      graphEditReply({
        status: "needs_clarification",
        snapshot: "snap-compact-1",
        conflicts: [compactConflict],
        dependencies: [outgoingDep],
        option_groups: {
          "og:scene": {
            actions: [
              { node_id: "n1", approach_id: "ap_refuse_help", outcomes: ["success", "failure"] },
            ],
            targets: [
              { node_id: "n2_end_a", turn: 2, kind: "ending" },
              { node_id: "n2_end_b", turn: 2, kind: "ending" },
            ],
          },
        },
      }),
    )(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });

    expect((within(panel).getByLabelText("Способ") as HTMLSelectElement).value).toBe("ap_refuse_help");
    expect((within(panel).getByLabelText("Исход") as HTMLSelectElement).value).toBe("success");
    expect((within(panel).getByLabelText("Цель") as HTMLSelectElement).value).toBe("n2_end_a");
    fireEvent.change(within(panel).getByLabelText("Цель"), { target: { value: "n2_end_b" } });

    const manualButton = within(panel).getByRole("button", { name: "Проверить и показать изменения" });
    expect(manualButton).toHaveProperty("disabled", false);
    fireEvent.click(manualButton);
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));

    expect(graphEditOf(spy.mock.calls[1][0])).toEqual({
      mode: "manual",
      request_id: expect.any(String),
      text: raw,
      expected_snapshot: "snap-compact-1",
      decisions: [{
        kind: "rebind_transition",
        conflict_key: "scene:n1:transition:t1_ok:ap_old",
        expected: {
          from_node_id: "n1",
          to_node_id: "n2_end_a",
          trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
        },
        approach_id: "ap_refuse_help",
        outcome: "success",
        target: { kind: "existing", node_id: "n2_end_b" },
      }],
    });
    const preview = await ui.findByRole("region", { name: "Предпросмотр правки графа" });
    expect(preview.textContent).toContain("n2_end_b");
  } finally {
    spy.mockRestore();
  }
});

it("deduplicates covered missing_transition on rebind while submitting unmatched conflict decision", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const raw = rawWithRefuseApproach(document);
  const onChange = vi.fn();
  const candidate = candidateDocument(document, { targetId: "n2_end_b" });
  const rebindConflict: GraphEditConflict = {
    code: "transition_missing_action",
    key: "scene:n1:transition:t1_ok:ap_old",
    path: "adventure.transitions[1]",
    message: "Переход «t1_ok» ссылается на удалённый способ «ap_old».",
    action: "rebind_transition",
    entity: {
      node_id: "n1",
      transition_id: "t1_ok",
      approach_id: "ap_old",
      outcome: "success",
      to_node_id: "n2_end_a",
    },
    details: {},
    allowed: { outcomes: ["success", "failure"] },
    option_group: "og:scene",
  };
  const coveredMissing: GraphEditConflict = {
    code: "missing_transition",
    key: "scene:n1:approach:ap_refuse_help:success",
    path: "adventure.turns[1].nodes[0]",
    message: "Для «ap_refuse_help» (success) нет перехода.",
    action: "add_transition",
    entity: { node_id: "n1", approach_id: "ap_refuse_help", outcome: "success" },
    details: {},
    allowed: { outcomes: ["success"] },
    option_group: "og:scene",
  };
  const unmatchedMissing: GraphEditConflict = {
    code: "missing_transition",
    key: "scene:n1:approach:ap_other:failure",
    path: "adventure.turns[1].nodes[0]",
    message: "Для «ap_other» (failure) нет перехода.",
    action: "add_transition",
    entity: { node_id: "n1", approach_id: "ap_other", outcome: "failure" },
    details: {},
    allowed: { outcomes: ["failure"] },
    option_group: "og:scene",
  };
  const outgoingDep: GraphEditDependency = {
    key: "transition:t1_ok",
    kind: "outgoing_transition",
    status: "changed",
    node_id: "n1",
    approach_id: "ap_old",
    details: {
      transition_id: "t1_ok",
      from_node_id: "n1",
      to_node_id: "n2_end_a",
      trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
    },
  };
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") {
      return manualReply(body, candidate, manualPreview("t1_ok", "n2_end_b"));
    }
    return respondToGraphRequest(
      graphEditReply({
        status: "needs_clarification",
        snapshot: "snap-dedup-1",
        conflicts: [rebindConflict, coveredMissing, unmatchedMissing],
        dependencies: [outgoingDep],
        option_groups: {
          "og:scene": {
            actions: [
              { node_id: "n1", approach_id: "ap_refuse_help", outcomes: ["success"] },
              { node_id: "n1", approach_id: "ap_other", outcomes: ["failure"] },
            ],
            targets: [
              { node_id: "n2_end_a", turn: 2, kind: "ending" },
              { node_id: "n2_end_b", turn: 2, kind: "ending" },
            ],
          },
        },
      }),
    )(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });

    expect(panel.textContent).toContain("Перепривязка закроет отсутствующий выход");
    expect(panel.textContent).toContain("Этот отсутствующий выход закроет перепривязка перехода t1_ok");

    // Only unmatchedMissing has an ID перехода input; coveredMissing form is hidden.
    const idInputs = within(panel).getAllByLabelText("ID перехода") as HTMLInputElement[];
    expect(idInputs).toHaveLength(1);
    fireEvent.change(idInputs[0], { target: { value: "t_unmatched_fail" } });
    fireEvent.change(within(panel).getAllByLabelText("Цель")[0], { target: { value: "n2_end_b" } });
    fireEvent.change(within(panel).getAllByLabelText("Цель")[1], { target: { value: "n2_end_a" } });

    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));

    expect(graphEditOf(spy.mock.calls[1][0])).toEqual({
      mode: "manual",
      request_id: expect.any(String),
      text: raw,
      expected_snapshot: "snap-dedup-1",
      decisions: [
        {
          kind: "rebind_transition",
          conflict_key: "scene:n1:transition:t1_ok:ap_old",
          expected: {
            from_node_id: "n1",
            to_node_id: "n2_end_a",
            trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
          },
          approach_id: "ap_refuse_help",
          outcome: "success",
          target: { kind: "existing", node_id: "n2_end_b" },
        },
        {
          kind: "add_transition",
          conflict_key: "scene:n1:approach:ap_other:failure",
          transition_id: "t_unmatched_fail",
          target: { kind: "existing", node_id: "n2_end_a" },
        },
      ],
    });
  } finally {
    spy.mockRestore();
  }
});

it("applies a server-ready candidate even when a pre-existing transition reference error shifts index", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  // Pre-existing reference error at adventure.transitions[3].to_node_id
  document.adventure.transitions[3].to_node_id = "missing_destination";
  const raw = rawWithRefuseApproach(document);
  const candidate = candidateDocument(document);
  // Simulate server removing transition t1_fail (index 2), shifting t1_unm from [3] to [2]
  candidate.adventure.transitions = candidate.adventure.transitions.filter((item) => item.id !== "t1_fail");
  const onChange = vi.fn();
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") return manualReply(body, candidate, manualPreview());
    return analyzeConflictResponse([missingTransitionConflict()])(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    const preview = await ui.findByRole("region", { name: "Предпросмотр правки графа" });

    fireEvent.click(within(preview).getByRole("button", { name: "Применить всё" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange.mock.calls[0][0]).toEqual(candidate);
    expect(ui.queryByText(/Замена не применена/i)).toBeNull();
  } finally {
    spy.mockRestore();
  }
});

it("rejects a structurally invalid server-ready candidate without calling onChange or altering node textarea", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const raw = rawWithRefuseApproach(document);
  const onChange = vi.fn();
  const invalidCandidate = { schema_version: 2, broken: true } as unknown as AdventureDocumentV2;
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const request = graphEditOf(body);
    if (request?.mode === "manual") return manualReply(body, invalidCandidate, manualPreview());
    return analyzeConflictResponse([missingTransitionConflict()])(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    const preview = await ui.findByRole("region", { name: "Предпросмотр правки графа" });

    fireEvent.click(within(preview).getByRole("button", { name: "Применить всё" }));
    expect(onChange).not.toHaveBeenCalled();
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
    expect(ui.getByRole("alert").textContent).toContain("Замена не применена");
  } finally {
    spy.mockRestore();
  }
});

it("collapses GraphConflictPanel without hiding or blocking the JSON editor and preserves answers", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const raw = rawWithRefuseApproach(document);
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) =>
    analyzeConflictResponse([missingTransitionConflict()])(body),
  );
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={vi.fn()} />);
    const ui = openJsonNodeEditor(container);
    const editor = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });

    fireEvent.change(within(panel).getByLabelText("Цель"), { target: { value: "n2_end_b" } });
    const toggle = within(panel).getByRole("button", { name: "Свернуть панель" });
    toggle.focus();
    fireEvent.click(toggle);

    expect(ui.queryByRole("dialog")).toBeNull();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(editor.ownerDocument.activeElement).toBe(toggle);
    // JSON textarea remains visible and editable while panel is collapsed
    expect(editor.hidden).toBe(false);
    expect(editor.disabled).toBe(false);
    expect(editor.readOnly).toBe(false);

    // Re-expand and verify entered manual answer is preserved
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(editor.ownerDocument.activeElement).toBe(toggle);
    expect((within(panel).getByLabelText("Цель") as HTMLSelectElement).value).toBe("n2_end_b");

    // Editing JSON while panel is collapsed also works (textarea is live & unblocked)
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    const editedRaw = raw.replace("Отказаться помогать", "Отказаться прямо сейчас");
    fireEvent.change(editor, { target: { value: editedRaw } });
    expect(editor.value).toBe(editedRaw);
  } finally {
    spy.mockRestore();
  }
});

it("keeps manual answers across tab and node switches in local preview mode without leaking across nodes", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const scene2 = structuredClone(document.adventure.turns[1].nodes[0]);
  scene2.id = "n1_other";
  scene2.title = "Сцена 2";
  document.adventure.turns[1].nodes.push(scene2);
  document.adventure.transitions.push(
    { id: "t2_ok", from_node_id: "n1_other", to_node_id: "n2_end_a", trigger: { kind: "approach", approach_id: "ap_check", outcome: "success" } },
    { id: "t2_fail", from_node_id: "n1_other", to_node_id: "n2_end_b", trigger: { kind: "approach", approach_id: "ap_check", outcome: "failure" } },
    { id: "t2_unm", from_node_id: "n1_other", to_node_id: "n2_end_b", trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" } },
  );
  const raw = rawWithRefuseApproach(document);
  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    const req = graphEditOf(body)!;
    return respondToGraphRequest(
      graphEditReply({
        request_id: req.request_id,
        node_id: body.node_id,
        status: "needs_clarification",
        snapshot: `snap-${body.node_id}`,
        conflicts: [
          missingTransitionConflict({
            key: `scene:${body.node_id}:approach:ap_refuse_help:success`,
            entity: { node_id: body.node_id, approach_id: "ap_refuse_help", outcome: "success" },
          }),
        ],
      }),
    )(body);
  });
  try {
    const { container } = render(<AdventureGraphEditor document={document} onChange={vi.fn()} />);
    const ui = openJsonNodeEditor(container);
    fireEvent.change(ui.getByLabelText("JSON узла"), { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.change(within(panel).getByLabelText("ID перехода"), { target: { value: "t_kept_across_tabs" } });
    fireEvent.change(within(panel).getByLabelText("Цель"), { target: { value: "n2_end_b" } });

    // Switch tab to Basic and node to n1_other, check that n1_other does NOT inherit n1's answers
    fireEvent.click(ui.getByRole("tab", { name: "Сцена и задача" }));
    fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 2/i }));
    fireEvent.click(ui.getByRole("tab", { name: "JSON" }));
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel2 = await ui.findByRole("region", { name: "Проверка связей узла" });
    expect((within(panel2).getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_ap_refuse_help_success");

    // Switch back to n1, re-check connections -> answers for n1 survived node & tab switches
    fireEvent.click(ui.getByRole("button", { name: /\[Сцена\] Сцена 1/i }));
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panelAgain = await ui.findByRole("region", { name: "Проверка связей узла" });
    expect((within(panelAgain).getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_kept_across_tabs");
    expect((within(panelAgain).getByLabelText("Цель") as HTMLSelectElement).value).toBe("n2_end_b");
  } finally {
    spy.mockRestore();
  }
});

it("clears displayed graph analysis/manual proposal and ignores delayed responses on tab hidden/return", async () => {
  resetAdventureAssistantStore();
  const document = sampleV2();
  const raw = rawWithRefuseApproach(document);
  const candidate = candidateDocument(document);
  const onChange = vi.fn();
  let visibility: DocumentVisibilityState = "visible";
  const descriptor = Object.getOwnPropertyDescriptor(window.document, "visibilityState");
  Object.defineProperty(window.document, "visibilityState", {
    configurable: true,
    get: () => visibility,
  });

  let resolveDelayedManual: ((value: Awaited<ReturnType<typeof authoring.askAdventureAssistant>>) => void) | undefined;
  let resolveDelayedAnalyze: ((value: Awaited<ReturnType<typeof authoring.askAdventureAssistant>>) => void) | undefined;
  let callIndex = 0;

  const spy = vi.spyOn(authoring, "askAdventureAssistant").mockImplementation(async (body) => {
    callIndex += 1;
    const req = graphEditOf(body)!;
    if (callIndex === 1) {
      return analyzeConflictResponse([missingTransitionConflict()])(body);
    }
    if (callIndex === 2) {
      return manualReply(body, candidate, manualPreview());
    }
    if (req.mode === "analyze") {
      return new Promise((resolve) => {
        resolveDelayedAnalyze = resolve;
      });
    }
    return new Promise((resolve) => {
      resolveDelayedManual = resolve;
    });
  });

  const removeDocSpy = vi.spyOn(window.document, "removeEventListener");
  try {
    const { container, unmount } = render(<AdventureGraphEditor document={document} onChange={onChange} />);
    const ui = openJsonNodeEditor(container);
    const editor = ui.getByLabelText("JSON узла") as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: raw } });
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const panel = await ui.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    await ui.findByRole("region", { name: "Предпросмотр правки графа" });

    // 1. Hide and return to tab -> displayed panel and ready proposal disappear; T untouched
    act(() => {
      visibility = "hidden";
      window.document.dispatchEvent(new Event("visibilitychange"));
      visibility = "visible";
      window.document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
    expect(ui.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
    expect(ui.queryByRole("button", { name: "Применить всё" })).toBeNull();
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
    expect(onChange).not.toHaveBeenCalled();

    // 2. Start in-flight analyze, hide & return tab before it resolves -> delayed response is ignored
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    await waitFor(() => expect(resolveDelayedAnalyze).toBeTypeOf("function"));
    act(() => {
      visibility = "hidden";
      window.document.dispatchEvent(new Event("visibilitychange"));
      visibility = "visible";
      window.document.dispatchEvent(new Event("visibilitychange"));
    });
    await act(async () => {
      const ignoredAnalyze = await analyzeConflictResponse([missingTransitionConflict()])({
        source: { kind: "preview", document: document as unknown as Record<string, unknown> },
        node_id: "n1",
        message: "check",
        history: [],
        graph_edit: { mode: "analyze", text: raw, request_id: "ignored-req" },
      });
      resolveDelayedAnalyze?.(ignoredAnalyze);
    });
    expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
    expect(ui.queryByRole("button", { name: "Применить всё" })).toBeNull();
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
    expect(onChange).not.toHaveBeenCalled();

    // 3. Re-check connections, start in-flight manual check, hide & return tab before manual resolves -> ignored
    callIndex = 0; // next call resolves analyze immediately, then manual delays
    fireEvent.click(ui.getByRole("button", { name: "Проверить связи" }));
    const freshPanel = await ui.findByRole("region", { name: "Проверка связей узла" });
    callIndex = 2; // force manual delay branch
    fireEvent.click(within(freshPanel).getByRole("button", { name: "Проверить и показать изменения" }));
    await waitFor(() => expect(resolveDelayedManual).toBeTypeOf("function"));
    act(() => {
      visibility = "hidden";
      window.document.dispatchEvent(new Event("visibilitychange"));
      visibility = "visible";
      window.document.dispatchEvent(new Event("visibilitychange"));
    });
    await act(async () => {
      resolveDelayedManual?.(
        manualReply(
          {
            source: { kind: "preview", document: document as unknown as Record<string, unknown> },
            node_id: "n1",
            message: "manual",
            history: [],
            graph_edit: {
              mode: "manual",
              text: raw,
              request_id: "ignored-manual",
              expected_snapshot: "snap-manual-1",
              decisions: [],
            },
          },
          candidate,
          manualPreview(),
        ),
      );
    });
    expect(ui.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
    expect(ui.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
    expect(ui.queryByRole("button", { name: "Применить всё" })).toBeNull();
    expect((ui.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
    expect(onChange).not.toHaveBeenCalled();

    // 4. Listener cleaned up on unmount
    unmount();
    expect(removeDocSpy.mock.calls.some(([type]) => type === "visibilitychange")).toBe(true);
  } finally {
    spy.mockRestore();
    removeDocSpy.mockRestore();
    if (descriptor) Object.defineProperty(window.document, "visibilityState", descriptor);
    else delete (window.document as { visibilityState?: unknown }).visibilityState;
  }
});
