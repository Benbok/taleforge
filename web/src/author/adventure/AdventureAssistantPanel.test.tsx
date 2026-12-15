import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdventureAssistantPanel, {
  adventureAssistantThreadKey,
  resetAdventureAssistantStore,
  useAdventureAssistantStore,
  type AssistantContextSnapshot,
} from "./AdventureAssistantPanel";
import type { AdventureDocumentV2 } from "./adventureDocument";
import { ApiError } from "../../lib/api";
import { authoring } from "../../lib/authoring";

function hasLoneSurrogate(text: string): boolean {
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        i += 1;
        continue;
      }
      return true;
    }
    if (code >= 0xdc00 && code <= 0xdfff) return true;
  }
  return false;
}

function sampleDocument(): AdventureDocumentV2 {
  return {
    schema_version: 2,
    world: {
      title: "Полигон",
      description: "Тестовый мир",
      rules: [],
      locations: [{ id: "loc_a", title: "Узел А", description: "Первая точка", features: [] }],
      passages: [],
      factions: [],
      npcs: [
        {
          id: "npc_1",
          title: "Страж",
          description: "У ворот",
          location_id: "loc_a",
          role: "Страж",
          motives: [],
          attitude: 0,
          known_fact_ids: [],
        },
      ],
      objects: [],
      items: [],
    },
    adventure: {
      title: "Тестовый граф",
      premise: "Проверка помощника.",
      hero_requirements: [],
      pregenerated_heroes: [],
      main_quest_id: "q_main",
      quests: [{ id: "q_main", title: "Квест", description: "Дойти до финала.", task_ids: ["t_1"] }],
      tasks: [
        {
          id: "t_1",
          title: "Задача",
          description: "Открыть путь.",
          stakes: "Время.",
          completion: { mode: "all", predicates: [] },
          routes: [
            {
              id: "r_1",
              title: "Маршрут",
              description: "Через сцену.",
              steps: [{ node_id: "n1", approach_id: "ap_check" }],
            },
          ],
        },
      ],
      facts: [],
      clues: [],
      initial_state: {
        node_id: "n1",
        location_id: "loc_a",
        existing_fact_ids: [],
        revealed_clue_ids: [],
        party_item_ids: [],
      },
      branches: [{ id: "br_a", title: "Ветка А" }],
      turns: [
        {
          number: 1,
          nodes: [
            {
              id: "n1",
              kind: "scene",
              title: "Сцена 1",
              description: "Описание 1",
              branch_id: "br_a",
              location_ids: ["loc_a"],
              npc_ids: ["npc_1"],
              npc_lines: [{ npc_id: "npc_1", text: "Реплика 1" }],
              clue_ids: [],
              object_ids: [],
              objective: "Исходная задача",
              approaches: [
                {
                  id: "ap_check",
                  title: "Проверка",
                  description: "Бросок",
                  location_ids: ["loc_a"],
                  requires: { mode: "all", predicates: [] },
                  check: { trait: "int", difficulty: 11 },
                  on_success: [],
                  on_failure: [],
                },
              ],
              unmatched: { description: "Не подходит", on_failure: [] },
            },
          ],
        },
        {
          number: 2,
          nodes: [
            {
              id: "n2_end",
              kind: "ending",
              title: "Финал",
              description: "Конец пути",
              branch_id: "br_a",
            },
          ],
        },
      ],
      transitions: [
        {
          id: "t_ok",
          from_node_id: "n1",
          to_node_id: "n2_end",
          trigger: { kind: "approach", approach_id: "ap_check", outcome: "success" },
        },
      ],
    },
  };
}

function renderPanel(overrides: Partial<Parameters<typeof AdventureAssistantPanel>[0]> = {}) {
  const doc = overrides.document ?? sampleDocument();
  const selectedNode =
    overrides.selectedNode !== undefined ? overrides.selectedNode : doc.adventure.turns[0].nodes[0];
  const onApplyDocument =
    overrides.onApplyDocument ??
    vi.fn<Parameters<typeof AdventureAssistantPanel>[0]["onApplyDocument"]>(() => ({ ok: true }));

  const utils = render(
    <AdventureAssistantPanel
      document={doc}
      selectedNode={selectedNode}
      source={overrides.source ?? { kind: "preview" }}
      historyDocId={overrides.historyDocId ?? "doc-1"}
      workspace={overrides.workspace ?? null}
      request={overrides.request ?? null}
      openSignal={overrides.openSignal}
      onConsumeRequest={overrides.onConsumeRequest}
      onApplyDocument={onApplyDocument}
      onSelectNode={overrides.onSelectNode}
      onClose={overrides.onClose}
    />,
  );

  return { ...utils, doc, selectedNode, onApplyDocument };
}

describe("AdventureAssistantPanel", () => {
  beforeEach(() => {
    resetAdventureAssistantStore();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    resetAdventureAssistantStore();
  });

  it("renders messages inside a bounded focusable scroll region while keeping composer, status and error outside", () => {
    const key = adventureAssistantThreadKey("anon", "doc-1");
    const store = useAdventureAssistantStore.getState();
    store.append(key, {
      id: "m1",
      role: "user",
      nodeId: "n1",
      nodeTitle: "Сцена 1",
      content: "Первый вопрос",
    });
    store.append(key, {
      id: "m2",
      role: "assistant",
      nodeId: "n1",
      nodeTitle: "Сцена 1",
      content: "Первый ответ",
      status: "answered",
    });
    store.setPending(key, true);
    store.setError(key, "Тестовая ошибка");

    renderPanel();

    const scrollRegion = screen.getByRole("region", { name: "История сообщений помощника" });
    expect(scrollRegion.getAttribute("tabindex")).toBe("0");
    expect(scrollRegion.className).toContain("max-h-[60vh]");
    expect(scrollRegion.className).toContain("sm:max-h-96");
    expect(scrollRegion.className).toContain("overflow-y-auto");
    expect(scrollRegion.className).toContain("min-w-0");
    expect(scrollRegion.className).toContain("space-y-2");

    expect(within(scrollRegion).getByText("Первый вопрос")).toBeTruthy();
    expect(within(scrollRegion).getByText("Первый ответ")).toBeTruthy();

    const input = screen.getByLabelText("Сообщение помощнику ИИ") as HTMLTextAreaElement;
    expect(input.maxLength).toBe(4000);
    expect(input.disabled).toBe(true);
    const submitButton = screen.getByRole("button", { name: "Отправка…" }) as HTMLButtonElement;
    expect(submitButton.disabled).toBe(true);
    const status = screen.getByRole("status");
    const alert = screen.getByRole("alert");

    expect(scrollRegion.contains(input)).toBe(false);
    expect(scrollRegion.contains(submitButton)).toBe(false);
    expect(scrollRegion.contains(status)).toBe(false);
    expect(scrollRegion.contains(alert)).toBe(false);
    expect(status.textContent).toContain("Помощник думает");
    expect(alert.textContent).toContain("Тестовая ошибка");
  });

  it("collapses, expands, and clears only the current thread while preserving seq, pending, and other threads", () => {
    renderPanel({ onClose: vi.fn() });

    expect(screen.queryByRole("region", { name: "История сообщений помощника" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Свернуть историю|Развернуть историю/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Очистить историю" })).toBeNull();

    const currentKey = adventureAssistantThreadKey("anon", "doc-1");
    const otherKey = adventureAssistantThreadKey("anon", "doc-other");

    act(() => {
      useAdventureAssistantStore.setState({
        threads: {
          [currentKey]: {
            messages: [
              { id: "c1", role: "user", nodeId: "n1", nodeTitle: "Сцена 1", content: "Текущий вопрос" },
              { id: "c2", role: "assistant", nodeId: "n1", nodeTitle: "Сцена 1", content: "Текущий ответ" },
            ],
            pending: true,
            error: "Сбой текущего потока",
            seq: 3,
          },
          [otherKey]: {
            messages: [{ id: "o1", role: "user", nodeId: "n1", nodeTitle: "Сцена 1", content: "Чужой вопрос" }],
            pending: false,
            error: "Чужая ошибка",
            seq: 5,
          },
        },
      });
    });

    const scrollRegion = screen.getByRole("region", { name: "История сообщений помощника" });
    const toggle = screen.getByRole("button", { name: "Свернуть историю" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(toggle.getAttribute("aria-controls")).toBe(scrollRegion.id);

    fireEvent.click(toggle);
    const collapsedToggle = screen.getByRole("button", { name: "Развернуть историю" });
    expect(collapsedToggle.getAttribute("aria-expanded")).toBe("false");
    expect(document.getElementById(scrollRegion.id)?.hidden).toBe(true);
    fireEvent.click(collapsedToggle);

    const clearBtn = screen.getByRole("button", { name: "Очистить историю" }) as HTMLButtonElement;
    expect(clearBtn.disabled).toBe(true);

    act(() => {
      useAdventureAssistantStore.getState().setPending(currentKey, false);
    });

    expect(clearBtn.disabled).toBe(false);
    const closeBtn = screen.getByRole("button", { name: "Закрыть помощника" });
    const submitBtn = screen.getByRole("button", { name: "Спросить" });
    expect(closeBtn.parentElement).toBe(submitBtn.parentElement);
    expect(closeBtn.parentElement?.firstElementChild).toBe(closeBtn);
    expect(closeBtn.compareDocumentPosition(submitBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(clearBtn);

    const state = useAdventureAssistantStore.getState();
    expect(state.threads[currentKey]).toEqual({ messages: [], pending: false, error: null, seq: 3 });
    expect(state.threads[otherKey]).toEqual({
      messages: [{ id: "o1", role: "user", nodeId: "n1", nodeTitle: "Сцена 1", content: "Чужой вопрос" }],
      pending: false,
      error: "Чужая ошибка",
      seq: 5,
    });
  });

  it("auto-scrolls only when near bottom and handles zero layout dimensions safely", async () => {
    const spy = vi.spyOn(authoring, "proposeAdventureEdit").mockResolvedValue({
      message: "Ответ без размеров",
      node_id: "n1",
      base_revision: 0,
      status: "answered",
      snapshot_token: "tok-scroll-1",
      proposal: null,
      issues: [],
    });

    renderPanel();
    fireEvent.change(screen.getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Тест" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("Ответ без размеров");
    expect(spy).toHaveBeenCalledTimes(1);

    cleanup();
    resetAdventureAssistantStore();

    const key = adventureAssistantThreadKey("anon", "doc-1");
    useAdventureAssistantStore.getState().append(key, {
      id: "m1",
      role: "user",
      nodeId: "n1",
      nodeTitle: "Сцена 1",
      content: "Первое",
    });

    renderPanel();
    const region = screen.getByRole("region", { name: "История сообщений помощника" });
    Object.defineProperties(region, {
      scrollHeight: { configurable: true, value: 1000 },
      clientHeight: { configurable: true, value: 300 },
      scrollTop: { configurable: true, writable: true, value: 680 },
    });
    fireEvent.scroll(region);

    act(() => {
      useAdventureAssistantStore.getState().append(key, {
        id: "m2",
        role: "assistant",
        nodeId: "n1",
        nodeTitle: "Сцена 1",
        content: "Второе",
      });
    });
    expect(region.scrollTop).toBe(1000);

    region.scrollTop = 100;
    fireEvent.scroll(region);
    act(() => {
      useAdventureAssistantStore.getState().append(key, {
        id: "m3",
        role: "assistant",
        nodeId: "n1",
        nodeTitle: "Сцена 1",
        content: "Третье",
      });
    });
    expect(region.scrollTop).toBe(100);
  });

  it("keeps one thread when focus node switches, sends workspace and capped history without splitting surrogate pairs", async () => {
    const doc = sampleDocument();
    const n1 = doc.adventure.turns[0].nodes[0];
    const n2 = doc.adventure.turns[1].nodes[0];

    const key = adventureAssistantThreadKey("anon", "doc-1");
    const store = useAdventureAssistantStore.getState();
    // Seed 21 messages; last 20 must be sent, and emoji at index 3898 must not be split
    const replyWithEmoji = `${"а".repeat(3898)}😀 хвост длинного ответа`;
    store.append(key, { id: "old-0", role: "user", nodeId: "n1", nodeTitle: "Сцена 1", content: "Старейшее" });
    for (let i = 1; i <= 19; i += 1) {
      store.append(key, { id: `m-${i}`, role: "user", nodeId: "n1", nodeTitle: "Сцена 1", content: `Вопрос ${i}` });
    }
    store.append(key, {
      id: "m-20",
      role: "assistant",
      nodeId: "n1",
      nodeTitle: "Сцена 1",
      content: replyWithEmoji,
    });

    const spy = vi.spyOn(authoring, "proposeAdventureEdit").mockImplementation(async (req) => ({
      message: `Ответ для ${req.node_id}`,
      node_id: req.node_id,
      base_revision: 0,
      status: "answered",
      snapshot_token: "tok-hist-1",
      proposal: null,
      issues: [],
    }));

    const { rerender } = render(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={n1}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        workspace={{ scope: "node", editor_text: '{"id":"n1"}' }}
        onApplyDocument={vi.fn(() => ({ ok: true }))}
      />,
    );

    expect(screen.getByText(/Фокус: Сцена 1 · n1/)).toBeTruthy();

    // Switch focus node to n2 -> same thread survives, focus updates
    rerender(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={n2}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        workspace={null}
        onApplyDocument={vi.fn(() => ({ ok: true }))}
      />,
    );

    expect(screen.getByText(/Фокус: Финал · n2_end/)).toBeTruthy();
    expect(screen.getByText("Вопрос 19")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Проверь финал" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));

    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    const req = spy.mock.calls[0][0];
    expect(req.node_id).toBe("n2_end");
    expect(req.workspace).toBeNull();
    expect(req.history).toHaveLength(20);
    expect(req.history?.[0].content).toBe("Вопрос 1");
    expect(req.history?.[19].node_id).toBe("n1");
    expect(req.history?.[19].content.length).toBe(3899);
    expect(hasLoneSurrogate(req.history?.[19].content ?? "")).toBe(false);
    expect(JSON.stringify(req.history)).not.toMatch(/\\ud[89a-f][0-9a-f]{2}/i);
  });

  it("renders proposal_ready diff (added/removed/changed), applies once, and supports reject without changing document", async () => {
    await import("../../components/confirmKit");
    const doc = sampleDocument();
    const before = `${"Старый текст. ".repeat(25)}\n\nПоследняя строка старой версии.`;
    const after = `${"Новый текст. ".repeat(25)}\n\nПоследняя строка предложения.`;
    const candidate = JSON.parse(JSON.stringify(doc)) as AdventureDocumentV2;
    candidate.adventure.turns[0].nodes[0].title = "Обновлённая сцена";
    const onApplyDocument = vi.fn<
      Parameters<typeof AdventureAssistantPanel>[0]["onApplyDocument"]
    >(() => ({ ok: true }));

    const spy = vi.spyOn(authoring, "proposeAdventureEdit")
      .mockResolvedValueOnce({
        message: "Подготовил четыре изменения.",
        node_id: "n1",
        base_revision: 5,
        status: "proposal_ready",
        snapshot_token: "tok-prop-1",
        issues: [],
        proposal: {
          scope: "document",
          operations: [],
          preview: [
            { path: "adventure.transitions[id=t_new]", kind: "added", before: null, after: { id: "t_new" } },
            { path: "adventure.transitions[id=t_old]", kind: "removed", before: { id: "t_old" }, after: null },
            { path: "adventure.turns[0].nodes[0].title", kind: "changed", before: "Сцена 1", after: "Обновлённая сцена" },
            { path: "adventure.turns[0].nodes[0].description", kind: "changed", before, after },
          ],
          candidate_document: candidate as unknown as Record<string, unknown>,
          remaining_issues: [{ code: "rem_1", path: "adventure.turns[0]", message: "Замечание осталось." }],
        },
      })
      .mockResolvedValueOnce({
        message: "Второе предложение для отклонения.",
        node_id: "n1",
        base_revision: 5,
        status: "proposal_ready",
        snapshot_token: "tok-prop-2",
        issues: [],
        proposal: {
          scope: "node",
          operations: [],
          preview: [{ path: "title", kind: "changed", before: "Сцена 1", after: "Отклонённая" }],
          candidate_document: candidate as unknown as Record<string, unknown>,
          remaining_issues: [],
        },
      });

    renderPanel({
      document: doc,
      source: { kind: "project", projectId: "p1", baseRevision: 5 },
      workspace: { scope: "node", editor_text: '{"id":"n1"}' },
      onApplyDocument,
    });

    const input = screen.getByLabelText("Сообщение помощнику ИИ");
    fireEvent.change(input, { target: { value: "Сделай правку" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("Подготовил четыре изменения.");

    expect(spy.mock.calls[0][0].workspace).toEqual({ scope: "node", editor_text: '{"id":"n1"}' });
    expect(screen.getByText(/Предложение изменений \(весь документ\)/)).toBeTruthy();
    expect(screen.getByText(/Замечание осталось\./)).toBeTruthy();

    const review = screen.getByRole("button", { name: "Посмотреть изменения" });
    fireEvent.click(review);
    const dialog = screen.getByRole("dialog", { name: "Просмотр изменений" });
    expect(dialog.textContent).toContain(before);
    expect(dialog.textContent).toContain(after);
    expect(dialog.textContent).toContain('"id": "t_new"');
    expect(dialog.textContent).toContain('"id": "t_old"');
    expect(onApplyDocument).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Закрыть просмотр" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(review);

    fireEvent.click(screen.getByRole("button", { name: "Применить" }));
    expect(onApplyDocument).toHaveBeenCalledTimes(1);
    expect(onApplyDocument.mock.calls[0][0]).toEqual(candidate);
    expect(screen.getByText("Применено к документу")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Применить" })).toBeNull();
    fireEvent.click(review);
    expect(screen.getByRole("dialog").textContent).toContain(after);
    fireEvent.click(screen.getByRole("button", { name: "Закрыть просмотр" }));

    // Second proposal: Reject does not apply
    fireEvent.change(input, { target: { value: "Другая правка" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("Второе предложение для отклонения.");
    expect(screen.getByText(/Предложение изменений \(узел\)/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Отклонить" }));
    expect(screen.getByText("Отклонено")).toBeTruthy();
    expect(onApplyDocument).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Применить" })).toBeNull();
  });

  it("rejects mismatched node_id, base_revision, or empty snapshot_token without applying", async () => {
    const doc = sampleDocument();
    const candidate = JSON.parse(JSON.stringify(doc)) as Record<string, unknown>;
    const onApplyDocument = vi.fn(() => ({ ok: true }));

    vi.spyOn(authoring, "proposeAdventureEdit")
      .mockResolvedValueOnce({
        message: "Чужой узел",
        node_id: "n_other",
        base_revision: 4,
        status: "proposal_ready",
        snapshot_token: "tok-1",
        issues: [],
        proposal: { scope: "node", operations: [], preview: [], candidate_document: candidate, remaining_issues: [] },
      })
      .mockResolvedValueOnce({
        message: "Чужая ревизия",
        node_id: "n1",
        base_revision: 99,
        status: "proposal_ready",
        snapshot_token: "tok-2",
        issues: [],
        proposal: { scope: "node", operations: [], preview: [], candidate_document: candidate, remaining_issues: [] },
      })
      .mockResolvedValueOnce({
        message: "Пустой токен",
        node_id: "n1",
        base_revision: 4,
        status: "proposal_ready",
        snapshot_token: "   ",
        issues: [],
        proposal: { scope: "node", operations: [], preview: [], candidate_document: candidate, remaining_issues: [] },
      });

    renderPanel({
      document: doc,
      source: { kind: "project", projectId: "p1", baseRevision: 4 },
      onApplyDocument,
    });

    const input = screen.getByLabelText("Сообщение помощнику ИИ");
    for (const q of ["Узел", "Ревизия", "Токен"]) {
      fireEvent.change(input, { target: { value: q } });
      fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
      await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/не соответствует/i));
      expect(screen.queryByRole("button", { name: "Применить" })).toBeNull();
    }
    expect(onApplyDocument).not.toHaveBeenCalled();
  });

  it("shows needs_clarification, validation_failed issues, answered replies, and 409/422 ApiErrors without altering document", async () => {
    const onApplyDocument = vi.fn(() => ({ ok: true }));

    vi.spyOn(authoring, "proposeAdventureEdit")
      .mockResolvedValueOnce({
        message: "Какой именно финал выбрать?",
        node_id: "n1",
        base_revision: 0,
        status: "needs_clarification",
        snapshot_token: "tok-clarify",
        issues: [],
        proposal: null,
      })
      .mockResolvedValueOnce({
        message: "План нарушает правила переходов.",
        node_id: "n1",
        base_revision: 0,
        status: "validation_failed",
        snapshot_token: "tok-val",
        issues: [{ code: "invalid_outcome", path: "adventure.transitions", message: "Автоспособ не может иметь failure." }],
        proposal: null,
      })
      .mockResolvedValueOnce({
        message: "Можно усилить описание сцены.",
        node_id: "n1",
        base_revision: 0,
        status: "answered",
        snapshot_token: "tok-ans",
        issues: [],
        proposal: null,
      })
      .mockRejectedValueOnce(new ApiError("Ревизия проекта устарела (текущая 7).", 409))
      .mockRejectedValueOnce(
        new ApiError("ошибка сервера (422)", 422, { detail: [{ loc: ["body", "message"], msg: "слишком коротко" }] }),
      );

    renderPanel({ onApplyDocument });
    const input = screen.getByLabelText("Сообщение помощнику ИИ");

    fireEvent.change(input, { target: { value: "Уточни" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("Какой именно финал выбрать?");
    expect(screen.getByText("Нужно уточнение")).toBeTruthy();

    fireEvent.change(input, { target: { value: "Сломай" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("План нарушает правила переходов.");
    expect(screen.getByText(/Автоспособ не может иметь failure/)).toBeTruthy();

    fireEvent.change(input, { target: { value: "Посоветуй" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("Можно усилить описание сцены.");

    fireEvent.change(input, { target: { value: "Конфликт 409" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    const err409 = await screen.findByText("Ревизия проекта устарела (текущая 7).");
    expect(err409.getAttribute("role")).toBe("alert");

    fireEvent.change(input, { target: { value: "Ошибка 422" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    const err422 = await screen.findByText(/body\.message: слишком коротко/);
    expect(err422.getAttribute("role")).toBe("alert");

    expect(onApplyDocument).not.toHaveBeenCalled();
  });

  it("marks proposal stale when document, editor_text, or snapshot changes (including A → B → A)", async () => {
    const doc = sampleDocument();
    const candidate = JSON.parse(JSON.stringify(doc)) as AdventureDocumentV2;
    const onApplyDocument = vi.fn(() => ({ ok: true }));

    vi.spyOn(authoring, "proposeAdventureEdit").mockResolvedValue({
      message: "Готово.",
      node_id: "n1",
      base_revision: 0,
      status: "proposal_ready",
      snapshot_token: "tok-stale",
      issues: [],
      proposal: {
        scope: "node",
        operations: [],
        preview: [{ path: "title", kind: "changed", before: "Сцена 1", after: "Сцена 2" }],
        candidate_document: candidate as unknown as Record<string, unknown>,
        remaining_issues: [],
      },
    });

    const { rerender } = render(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={doc.adventure.turns[0].nodes[0]}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        workspace={{ scope: "node", editor_text: "A" }}
        onApplyDocument={onApplyDocument}
      />,
    );

    fireEvent.change(screen.getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Обнови" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await screen.findByText("Готово.");
    expect((screen.getByRole("button", { name: "Применить" }) as HTMLButtonElement).disabled).toBe(false);

    // Editor text A -> B -> A must permanently stale the proposal
    rerender(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={doc.adventure.turns[0].nodes[0]}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        workspace={{ scope: "node", editor_text: "B" }}
        onApplyDocument={onApplyDocument}
      />,
    );
    rerender(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={doc.adventure.turns[0].nodes[0]}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        workspace={{ scope: "node", editor_text: "A" }}
        onApplyDocument={onApplyDocument}
      />,
    );

    const applyBtn = screen.getByRole("button", { name: "Применить" }) as HTMLButtonElement;
    expect(applyBtn.disabled).toBe(true);
    expect(screen.getByText(/Контекст изменился после ответа/)).toBeTruthy();

    // Synchronous guard blocks apply even if disabled attribute is stripped
    applyBtn.removeAttribute("disabled");
    fireEvent.click(applyBtn);
    expect(onApplyDocument).not.toHaveBeenCalled();

    // Sanity check snapshot type export
    const snap: AssistantContextSnapshot | undefined = Object.values(
      useAdventureAssistantStore.getState().threads,
    )[0]?.messages.find((m) => m.proposal)?.proposal?.snapshot;
    expect(snap?.editorText).toBe("A");
  });

  it("focuses input (or heading when disabled) on initial openSignal mount, on repeated openSignal, and after remount", async () => {
    const spy = vi.spyOn(authoring, "proposeAdventureEdit").mockImplementation(() => new Promise(() => {}));

    const { rerender, unmount } = renderPanel({ openSignal: 1 });
    const input = screen.getByLabelText("Сообщение помощнику ИИ") as HTMLTextAreaElement;
    expect(document.activeElement).toBe(input);

    input.blur();
    expect(document.activeElement).not.toBe(input);

    rerender(
      <AdventureAssistantPanel
        document={sampleDocument()}
        selectedNode={sampleDocument().adventure.turns[0].nodes[0]}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        openSignal={2}
        onApplyDocument={vi.fn(() => ({ ok: true }))}
      />,
    );
    expect(document.activeElement).toBe(screen.getByLabelText("Сообщение помощнику ИИ"));

    unmount();
    renderPanel({ openSignal: 3 });
    expect(document.activeElement).toBe(screen.getByLabelText("Сообщение помощнику ИИ"));

    cleanup();
    renderPanel({ openSignal: 4, selectedNode: null });
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Помощник ИИ" }));

    cleanup();
    renderPanel({ openSignal: 5, request: { id: 1, text: "Исправь JSON" } });
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Помощник ИИ" }));
  });

  it("queues incoming request while pending instead of consuming and dropping it", async () => {
    let resolveFirst:
      | ((value: Awaited<ReturnType<typeof authoring.proposeAdventureEdit>>) => void)
      | undefined;
    const spy = vi
      .spyOn(authoring, "proposeAdventureEdit")
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockResolvedValueOnce({
        message: "Ответ на запрос из JSON",
        node_id: "n1",
        base_revision: 0,
        status: "answered",
        snapshot_token: "tok-q-2",
        proposal: null,
        issues: [],
      });

    const onConsumeRequest = vi.fn();
    const doc = sampleDocument();
    const node = doc.adventure.turns[0].nodes[0];
    const onApplyDocument = vi.fn(() => ({ ok: true }));

    const { rerender } = render(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={node}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        request={null}
        onConsumeRequest={onConsumeRequest}
        onApplyDocument={onApplyDocument}
      />,
    );

    fireEvent.change(screen.getByLabelText("Сообщение помощнику ИИ"), { target: { value: "Первый вопрос" } });
    fireEvent.click(screen.getByRole("button", { name: "Спросить" }));
    await waitFor(() => expect(resolveFirst).toBeTypeOf("function"));

    rerender(
      <AdventureAssistantPanel
        document={doc}
        selectedNode={node}
        source={{ kind: "preview" }}
        historyDocId="doc-1"
        request={{ id: 1, text: "Исправь JSON" }}
        onConsumeRequest={onConsumeRequest}
        onApplyDocument={onApplyDocument}
      />,
    );

    expect(onConsumeRequest).not.toHaveBeenCalled();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status").textContent).toContain("в очереди");

    await act(async () => {
      resolveFirst?.({
        message: "Первый ответ",
        node_id: "n1",
        base_revision: 0,
        status: "answered",
        snapshot_token: "tok-q-1",
        proposal: null,
        issues: [],
      });
    });

    await screen.findByText("Ответ на запрос из JSON");
    expect(onConsumeRequest).toHaveBeenCalledTimes(1);
    expect(onConsumeRequest).toHaveBeenCalledWith(1);
    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[1][0].message).toBe("Исправь JSON");
  });

  it("scrolls to bottom when expanding collapsed history if new messages arrived while collapsed", () => {
    const key = adventureAssistantThreadKey("anon", "doc-1");
    useAdventureAssistantStore.getState().append(key, {
      id: "m1",
      role: "user",
      nodeId: "n1",
      nodeTitle: "Сцена 1",
      content: "Первое",
    });

    renderPanel();
    const region = screen.getByRole("region", { name: "История сообщений помощника" });
    let currentScrollHeight = 1000;
    Object.defineProperties(region, {
      scrollHeight: { configurable: true, get: () => currentScrollHeight },
      clientHeight: { configurable: true, value: 300 },
      scrollTop: { configurable: true, writable: true, value: 700 },
    });
    fireEvent.scroll(region);

    fireEvent.click(screen.getByRole("button", { name: "Свернуть историю" }));

    currentScrollHeight = 1400;
    act(() => {
      useAdventureAssistantStore.getState().append(key, {
        id: "m2",
        role: "assistant",
        nodeId: "n1",
        nodeTitle: "Сцена 1",
        content: "Новое сообщение",
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "Развернуть историю" }));
    expect(region.scrollTop).toBe(1400);
  });
});
