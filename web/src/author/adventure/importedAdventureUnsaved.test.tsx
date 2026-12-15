import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { within } from "@testing-library/react";
import { useSession } from "../../stores/session";
import ImportedAdventureProject from "./ImportedAdventureProject";
import exampleV2 from "./adventure-v2.example.json";
import type { AdventureDocumentV2 } from "./adventureDocument";
import type { GraphEditConflict, GraphEditReply } from "../../lib/api.gen";
import { unsavedBackupKey } from "./unsavedBackup";

const baseDoc = exampleV2 as unknown as AdventureDocumentV2;

function renderProject(projectId = "p1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ImportedAdventureProject projectId={projectId} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function stubServer(
  document: AdventureDocumentV2,
  initialLaunchSettings: Partial<{
    collect_duration_sec: number;
    voting_duration_sec: number;
    roll_duration_sec: number;
    players: number;
  }> = {},
  options: { failLaunchSettingsPut?: boolean } = {},
) {
  const state = {
    document,
    revision: 1,
    failLaunchSettingsPut: Boolean(options.failLaunchSettingsPut),
    launchSettingsPutCalls: 0,
    launchSettings: {
      collect_duration_sec: 120,
      voting_duration_sec: 60,
      roll_duration_sec: 60,
      players: 4,
      ...initialLaunchSettings,
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/launch-settings")) {
        if (method === "PUT") {
          state.launchSettingsPutCalls += 1;
          if (state.failLaunchSettingsPut) {
            return new Response(JSON.stringify({ detail: { message: "Сбой сохранения" } }), {
              status: 500,
              headers: { "Content-Type": "application/json" },
            });
          }
          state.launchSettings = JSON.parse(String(init?.body ?? "{}")) as typeof state.launchSettings;
        }
        return new Response(JSON.stringify(state.launchSettings));
      }
      if (method === "PUT" && url.includes("/adventure-document")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          expected_revision: number;
          document: AdventureDocumentV2;
        };
        state.document = body.document;
        state.revision = body.expected_revision + 1;
        return new Response(JSON.stringify({ id: "d1", revision: state.revision, title: "t", document: state.document }));
      }
      return new Response(
        JSON.stringify({ id: "d1", revision: state.revision, title: state.document.adventure.title, document: state.document }),
      );
    }),
  );
  return state;
}

async function editFirstSceneObjective(value: string) {
  // Several scenes share the "[Сцена]" prefix: grab the first outline entry.
  const [firstScene] = await screen.findAllByRole("button", { name: /^\[Сцена\]/ });
  fireEvent.click(firstScene);
  const goal = (await screen.findByLabelText("Ближайшая задача узла")) as HTMLInputElement;
  fireEvent.change(goal, { target: { value } });
  return goal;
}

describe("unsaved revisions in the imported project editor", () => {
  beforeEach(() => {
    useSession.setState({ user: { id: "u1", name: "Author", platform_role: "admin" } as never });
    sessionStorage.clear();
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    useSession.setState({ user: null });
    sessionStorage.clear();
  });

  it("loads, clamps, persists, and reopens test game launch settings", async () => {
    const state = stubServer(structuredClone(baseDoc), {
      collect_duration_sec: 45,
      voting_duration_sec: 30,
      roll_duration_sec: 20,
      players: 2,
    });
    renderProject();

    const collect = (await screen.findByLabelText("Сбор заявок (сек)")) as HTMLInputElement;
    const voting = screen.getByLabelText("Голосование (сек)") as HTMLInputElement;
    const roll = screen.getByLabelText("Бросок (сек)") as HTMLInputElement;
    const players = screen.getByLabelText("Мест игроков") as HTMLInputElement;
    await waitFor(() => expect(collect.value).toBe("45"));
    expect(voting.value).toBe("30");
    expect(roll.value).toBe("20");
    expect(players.value).toBe("2");

    fireEvent.change(collect, { target: { value: "9999" } });
    expect(collect.value).toBe("3600");
    fireEvent.change(voting, { target: { value: "0" } });
    expect(voting.value).toBe("1");
    fireEvent.change(roll, { target: { value: "75" } });
    fireEvent.change(players, { target: { value: "9" } });
    expect(players.value).toBe("6");
    fireEvent.blur(roll);

    await waitFor(() =>
      expect(state.launchSettings).toEqual({
        collect_duration_sec: 3600,
        voting_duration_sec: 1,
        roll_duration_sec: 75,
        players: 6,
      }),
    );
    expect(await screen.findByText("Параметры сохранены.")).toBeTruthy();

    cleanup();
    renderProject();
    const reopened = (await screen.findByLabelText("Сбор заявок (сек)")) as HTMLInputElement;
    await waitFor(() => expect(reopened.value).toBe("3600"));
    expect((screen.getByLabelText("Голосование (сек)") as HTMLInputElement).value).toBe("1");
    expect((screen.getByLabelText("Бросок (сек)") as HTMLInputElement).value).toBe("75");
    expect((screen.getByLabelText("Мест игроков") as HTMLInputElement).value).toBe("6");
  });

  it("stops auto-saving launch settings after an error and retries on demand", async () => {
    const state = stubServer(structuredClone(baseDoc), {}, { failLaunchSettingsPut: true });
    renderProject();

    const collect = (await screen.findByLabelText("Сбор заявок (сек)")) as HTMLInputElement;
    await waitFor(() => expect(collect.value).toBe("120"));
    fireEvent.change(collect, { target: { value: "90" } });
    fireEvent.blur(collect);

    expect(await screen.findByText(/Не удалось сохранить параметры: Сбой сохранения/)).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(state.launchSettingsPutCalls).toBe(1);
    expect(collect.value).toBe("90");

    state.failLaunchSettingsPut = false;
    fireEvent.click(
      within(screen.getByRole("alert")).getByRole("button", { name: "Повторить" }),
    );
    await waitFor(() => expect(state.launchSettings.collect_duration_sec).toBe(90));
    expect(state.launchSettingsPutCalls).toBe(2);
    expect(await screen.findByText("Параметры сохранены.")).toBeTruthy();
  });

  it("says why saving is unavailable when nothing was edited yet", async () => {
    stubServer(structuredClone(baseDoc));
    renderProject();

    await screen.findByText(/Исходная ревизия 1/);
    const button = screen.getByRole("button", { name: "Сохранить ревизию" });
    expect(button).toHaveProperty("disabled", true);
    expect(button.getAttribute("title")).toBe("Нет изменений с последней сохранённой ревизии");
    expect(screen.getByText(/Изменений нет: правьте граф/)).toBeTruthy();
  });

  it("explains a blocked save when the graph has validation errors", async () => {
    const broken = structuredClone(baseDoc);
    broken.adventure.transitions[0].to_node_id = "n_does_not_exist";
    stubServer(broken);
    renderProject();

    await screen.findByText(/Исходная ревизия 1/);
    const blocked = await waitFor(() => screen.getByText(/Сохранение заблокировано: \d+ ошиб/));
    expect(blocked.textContent).toContain("Первая:");
    const button = screen.getByRole("button", { name: "Сохранить ревизию" });
    expect(button).toHaveProperty("disabled", true);
    expect(button.getAttribute("title")).toMatch(/Нельзя сохранить: ошибок графа/);
  });

  it("keeps a local backup of unsaved edits and offers it after reopening", async () => {
    stubServer(structuredClone(baseDoc));
    renderProject();

    await editFirstSceneObjective("Правка, которую не сохранили");
    await waitFor(() => expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toBeTruthy());

    cleanup();
    renderProject();

    await screen.findByText(/Найдены несохранённые правки от/);
    fireEvent.click(screen.getByRole("button", { name: "Восстановить" }));

    const [firstScene] = await screen.findAllByRole("button", { name: /^\[Сцена\]/ });
    fireEvent.click(firstScene);
    const restored = (await screen.findByLabelText("Ближайшая задача узла")) as HTMLInputElement;
    expect(restored.value).toBe("Правка, которую не сохранили");
    expect(screen.getByRole("button", { name: "Сохранить ревизию" })).toHaveProperty("disabled", false);
  });

  it("keeps an un-restored backup intact on the first new edit and checkpoints the new edit separately", async () => {
    const doc = structuredClone(baseDoc);
    stubServer(structuredClone(doc));
    const sceneA = doc.adventure.turns[1].nodes[0];
    const oldDoc = structuredClone(doc);
    const oldScene = oldDoc.adventure.turns[1].nodes[0];
    if (oldScene.kind === "scene") oldScene.objective = "Старая резервная копия";
    const oldDrafts = {
      nodes: [{
        id: sceneA.id,
        base: JSON.stringify(sceneA, null, 2),
        text: JSON.stringify({ ...sceneA, title: "Старый черновик из копии" }, null, 2),
      }],
    };
    sessionStorage.setItem(unsavedBackupKey("p1"), JSON.stringify({
      projectId: "p1",
      baseRevision: 1,
      savedAt: new Date().toISOString(),
      document: oldDoc,
      jsonDrafts: oldDrafts,
    }));

    renderProject("p1");
    await screen.findByText(/Найдены несохранённые правки от/);

    await editFirstSceneObjective("Новая правка поверх непринятой копии");

    // Предложение остаётся, старая запись не перезаписана новой правкой.
    expect(screen.getByText(/Найдены несохранённые правки от/)).toBeTruthy();
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toContain("Старый черновик из копии");
    const sessionKeys = Array.from({ length: sessionStorage.length }, (_, index) => sessionStorage.key(index))
      .filter((key): key is string => Boolean(key && key.includes(":session:p1:")));
    expect(sessionKeys).toHaveLength(1);
    expect(sessionStorage.getItem(sessionKeys[0])).toContain("Новая правка поверх непринятой копии");

    // Явный отказ от старой копии: она удаляется, а новая правка получает основной ключ.
    fireEvent.click(screen.getByRole("button", { name: "Отклонить" }));
    await waitFor(() => expect(screen.queryByText(/Найдены несохранённые правки/)).toBeNull());
    await waitFor(() =>
      expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toContain("Новая правка поверх непринятой копии"),
    );
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).not.toContain("Старый черновик из копии");
    expect(sessionStorage.getItem(sessionKeys[0])).toBeNull();
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value)
      .toBe("Новая правка поверх непринятой копии");
  });

  it("restores the preserved old backup after a first new edit when the author explicitly chooses it", async () => {
    const doc = structuredClone(baseDoc);
    stubServer(structuredClone(doc));
    const oldDoc = structuredClone(doc);
    const oldScene = oldDoc.adventure.turns[1].nodes[0];
    if (oldScene.kind === "scene") oldScene.objective = "Старая резервная копия";
    sessionStorage.setItem(unsavedBackupKey("p1"), JSON.stringify({
      projectId: "p1",
      baseRevision: 1,
      savedAt: new Date().toISOString(),
      document: oldDoc,
    }));

    renderProject("p1");
    await screen.findByText(/Найдены несохранённые правки от/);
    await editFirstSceneObjective("Новая правка перед восстановлением");
    fireEvent.click(screen.getByRole("button", { name: "Восстановить" }));

    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value)
      .toBe("Старая резервная копия");
    // Восстановление снимка не должно уничтожать отдельную копию текущей правки.
    fireEvent.click(await screen.findByRole("button", { name: "Восстановить" }));
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value)
      .toBe("Новая правка перед восстановлением");
  });

  it("drops the backup once a revision is saved", async () => {
    const server = stubServer(structuredClone(baseDoc));
    renderProject();

    await editFirstSceneObjective("Сохраню сразу");
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Исходная ревизия 2/);

    expect(server.revision).toBe(2);
    await waitFor(() => expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toBeNull());
    expect(screen.queryByText(/Найдены несохранённые правки/)).toBeNull();
  });

  it("warns the browser before leaving with unsaved edits", async () => {
    stubServer(structuredClone(baseDoc));
    renderProject();

    await screen.findByText(/Исходная ревизия 1/);
    const clean = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);

    await editFirstSceneObjective("Черновик правки");
    const dirty = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });

  it("recovers raw branch JSON after immediate navigation, then saves the whole new branch", async () => {
    const server = stubServer(structuredClone(baseDoc));
    const project = renderProject();
    fireEvent.click((await screen.findAllByRole("button", { name: /^\[Сцена\]/ }))[0]);
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const nodeArea = screen.getByLabelText("JSON узла") as HTMLTextAreaElement;
    const node = JSON.parse(nodeArea.value);
    node.approaches.push({
      id: "ap_new", title: "Обход", description: "Идти в обход", location_ids: node.location_ids,
      requires: { mode: "all", predicates: [] }, check: null, on_success: [], on_failure: [],
    });
    const raw = JSON.stringify(node);
    fireEvent.change(nodeArea, { target: { value: raw } });
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    expect(screen.getByRole("button", { name: "Сохранить ревизию" })).toHaveProperty("disabled", true);

    project.unmount();
    renderProject();
    fireEvent.click(await screen.findByRole("button", { name: "Восстановить" }));
    fireEvent.click(screen.getAllByRole("button", { name: /^\[Сцена\]/ })[0]);
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(raw);
    fireEvent.click(screen.getByRole("button", { name: "Применить JSON" }));
    fireEvent.click(screen.getByRole("button", { name: "Открыть «Документ целиком»" }));
    const fullArea = screen.getByLabelText("JSON документа") as HTMLTextAreaElement;
    const edited = JSON.parse(fullArea.value) as AdventureDocumentV2;
    const a = edited.adventure;
    const turn = a.turns.findIndex((t) => t.nodes.some((n) => n.id === node.id));
    a.branches.push({ id: "br_new", title: "Обходная ветка" });
    a.turns[turn + 1].nodes.push({ id: "n_new", kind: "ending", title: "Финал обхода", description: "Другой финал", branch_id: "br_new" });
    a.transitions.push({ id: "tr_new", from_node_id: node.id, to_node_id: "n_new", trigger: {kind: "approach", approach_id: "ap_new", outcome: "success"} });
    fireEvent.change(fullArea, { target: { value: JSON.stringify(edited) } });
    fireEvent.click(screen.getByRole("button", { name: "Применить JSON" }));
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Сохранена новая ревизия 2/);
    expect(server.document).toEqual(edited);
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toBeNull();
  });

  it("backs up applied changes even if the project unmounts immediately", async () => {
    stubServer(structuredClone(baseDoc));
    const project = renderProject();
    await editFirstSceneObjective("Не ждать таймера");
    project.unmount();
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toContain("Не ждать таймера");
  });

  it("playtests the selected unsaved node inline and reports the transition", async () => {
    stubServer(structuredClone(baseDoc));
    const originalFetch = globalThis.fetch;
    const start = vi.fn();
    const turn = vi.fn();
    const scene = baseDoc.adventure.turns[1].nodes[0];
    const view = {
      id: "run", step: 0, node_id: scene.id, node_title: scene.title, node_kind: "scene", turn_number: 1,
      finished: false, blocks: [{ role: "narration", text: "Мастер описывает черновик." }],
    };
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/node-playtests")) {
        start(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify(view), { status: 201 });
      }
      if (url.endsWith("/node-playtests/run/turns")) {
        turn(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ ...view, step: 1, node_title: "Финал обхода", node_kind: "ending",
          finished: true, blocks: [{ role: "narration", text: "Вы прошли в обход." }],
          transition: { id: "tr_new", from_title: scene.title, to_title: "Финал обхода", outcome: "success" },
        }));
      }
      return originalFetch(input, init);
    });
    renderProject();
    await editFirstSceneObjective("Несохранённая задача");
    fireEvent.click(screen.getByRole("button", { name: "Тестировать узел" }));
    await screen.findByText("Мастер описывает черновик.");
    expect(start).toHaveBeenCalledWith({
      node_id: scene.id, document: expect.objectContaining({ adventure: expect.objectContaining({
        turns: expect.arrayContaining([expect.objectContaining({ nodes: expect.arrayContaining([
          expect.objectContaining({ id: scene.id, objective: "Несохранённая задача" }),
        ]) })]),
      }) }),
    });
    fireEvent.change(screen.getByLabelText("Действие или реплика"), { target: { value: "Иду в обход" } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    await screen.findByText("Вы прошли в обход.");
    expect(turn).toHaveBeenCalledWith({ text: "Иду в обход", step: 0 });
    expect(screen.getByText(/tr_new/).textContent).toContain("Финал обхода");
    expect(screen.getByText(/Исходная ревизия 1/)).toBeTruthy();
  });

  it("recovers raw T and manual answers per project and node without restoring ready state", async () => {
    const doc = structuredClone(baseDoc);
    // Ensure at least two scene nodes exist for cross-node isolation check
    const sceneA = doc.adventure.turns[1].nodes[0];
    const sceneB = structuredClone(sceneA);
    sceneB.id = "scene_b";
    sceneB.title = "Сцена Б";
    if (sceneB.kind === "scene") {
      sceneB.approaches = [{ ...sceneB.approaches[0], id: "ap_b" }];
    }
    doc.adventure.turns[1].nodes.push(sceneB);
    const endingTarget = doc.adventure.turns.at(-1)!.nodes[0]?.id ?? "n_end";
    const secondTarget = doc.adventure.turns.at(-1)!.nodes[1]?.id ?? endingTarget;
    if (sceneB.kind === "scene") {
      doc.adventure.transitions.push(
        { id: "tr_b_ok", from_node_id: "scene_b", to_node_id: endingTarget, trigger: { kind: "approach", approach_id: "ap_b", outcome: "success" } },
        { id: "tr_b_fail", from_node_id: "scene_b", to_node_id: endingTarget, trigger: { kind: "approach", approach_id: "ap_b", outcome: "failure" } },
        { id: "tr_b_unm", from_node_id: "scene_b", to_node_id: endingTarget, trigger: { kind: "approach", approach_id: "$unmatched", outcome: "failure" } },
      );
    }

    const analyzeRequests: Array<{ node_id: string; text: string }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/adventure-document") && method === "GET") {
        return new Response(JSON.stringify({ id: "d1", revision: 1, title: doc.adventure.title, document: doc }));
      }
      if (url === "/api/author/adventure-assistant/messages" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          node_id: string;
          graph_edit?: { mode: string; text: string; request_id: string; expected_snapshot?: string };
        };
        const req = body.graph_edit!;
        if (req.mode === "analyze") {
          analyzeRequests.push({ node_id: body.node_id, text: req.text });
          const conflict: GraphEditConflict = {
            code: "missing_transition",
            key: `scene:${body.node_id}:approach:ap_new:success`,
            message: "Нужен переход.",
            action: "add_transition",
            entity: { node_id: body.node_id, approach_id: "ap_new", outcome: "success" },
            details: {},
            allowed: {
              actions: [{ node_id: body.node_id, approach_id: "ap_new", outcomes: ["success"] }],
              outcomes: ["success"],
              targets: [
                { node_id: endingTarget, turn: 2, kind: "ending" },
                { node_id: secondTarget, turn: 2, kind: "ending" },
              ],
            },
          };
          const reply: GraphEditReply = {
            request_id: req.request_id,
            snapshot: `snap-${body.node_id}`,
            status: "needs_clarification",
            node_id: body.node_id,
            turn: 1,
            changes: [],
            dependencies: [],
            conflicts: [conflict],
            questions: [],
            issues: [],
            operations: [],
          };
          return new Response(JSON.stringify({ message: "ok", node_id: body.node_id, base_revision: 1, graph_edit: reply }));
        }
        const reply: GraphEditReply = {
          request_id: req.request_id,
          snapshot: req.expected_snapshot!,
          status: "ready",
          node_id: body.node_id,
          turn: 1,
          changes: [],
          dependencies: [],
          conflicts: [],
          questions: [],
          issues: [],
          operations: [],
          preview: { author: [], links: [{ path: "adventure.transitions", kind: "added", before: null, after: { id: "t_new" } }], total: [] },
          candidate_document: doc as never,
        };
        return new Response(JSON.stringify({ message: "ok", node_id: body.node_id, base_revision: 1, graph_edit: reply }));
      }
      return new Response("{}", { status: 404 });
    }));

    const project = renderProject("p1");
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const editedNode = structuredClone(sceneA);
    if (editedNode.kind === "scene") {
      editedNode.approaches.push({
        id: "ap_new", title: "Новый", description: "Описание", location_ids: editedNode.location_ids,
        requires: { mode: "all", predicates: [] }, check: null, on_success: [], on_failure: [],
      });
    }
    const rawT = JSON.stringify(editedNode, null, 2);
    fireEvent.change(screen.getByLabelText("JSON узла"), { target: { value: rawT } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));

    const panel = await screen.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.change(within(panel).getByLabelText("ID перехода"), { target: { value: "t_custom_refuse" } });
    fireEvent.change(within(panel).getByLabelText("Цель"), { target: { value: secondTarget } });
    fireEvent.click(within(panel).getByRole("button", { name: "Проверить и показать изменения" }));
    await screen.findByRole("region", { name: "Предпросмотр правки графа" });
    expect(screen.getByRole("button", { name: "Применить всё" })).toBeTruthy();

    // Reload / remount project p1
    project.unmount();
    const reopened = renderProject("p1");
    const banner = await screen.findByText(/Найдены несохранённые правки от/);
    expect(banner.textContent).toMatch(/черновики JSON/i);
    expect(banner.textContent).toMatch(/ответы проверки связей/i);

    // Before clicking restore, nothing is restored
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).not.toBe(rawT);
    expect(screen.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Применить всё" })).toBeNull();

    // Restore via consent banner
    fireEvent.click(screen.getByRole("button", { name: "Восстановить" }));
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawT);
    // NEVER restore analysis result, preview, or ready state
    expect(screen.queryByRole("region", { name: "Проверка связей узла" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Применить всё" })).toBeNull();

    // Explicitly re-check connections -> sends new analyze request and prefills restored answers
    const callsBefore = analyzeRequests.length;
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));
    await waitFor(() => expect(analyzeRequests.length).toBe(callsBefore + 1));
    const restoredPanel = await screen.findByRole("region", { name: "Проверка связей узла" });
    expect((within(restoredPanel).getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_custom_refuse");
    expect((within(restoredPanel).getByLabelText("Цель") as HTMLSelectElement).value).toBe(secondTarget);
    expect(screen.queryByRole("button", { name: "Применить всё" })).toBeNull();

    // Answers for sceneA do not leak to sceneB
    fireEvent.click(screen.getByRole("button", { name: /\[Сцена\] Сцена Б/ }));
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));
    const panelB = await screen.findByRole("region", { name: "Проверка связей узла" });
    expect((within(panelB).getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_ap_new_success");

    // Answers for p1 do not leak to p2
    reopened.unmount();
    renderProject("p2");
    await screen.findByText(/Исходная ревизия 1/);
    expect(screen.queryByText(/Найдены несохранённые правки/)).toBeNull();
  });

  it("ignores stale restored answers when stored raw text does not match restored editor text", async () => {
    const doc = structuredClone(baseDoc);
    const sceneA = doc.adventure.turns[1].nodes[0];
    const endingTarget = doc.adventure.turns.at(-1)!.nodes[0]?.id ?? "n_end";
    const secondTarget = doc.adventure.turns.at(-1)!.nodes[1]?.id ?? endingTarget;
    sessionStorage.setItem(unsavedBackupKey("p1"), JSON.stringify({
      projectId: "p1",
      baseRevision: 1,
      savedAt: new Date().toISOString(),
      document: doc,
      jsonDrafts: { nodes: [{ id: sceneA.id, base: JSON.stringify(sceneA, null, 2), text: JSON.stringify({ ...sceneA, title: "Другой текст" }, null, 2) }] },
      graphEdits: [{
        nodeId: sceneA.id,
        text: JSON.stringify({ ...sceneA, title: "Устаревший текст" }, null, 2),
        answers: { [`scene:${sceneA.id}:approach:ap_new:success`]: { transitionId: "t_stale", targetMode: "existing", targetNodeId: secondTarget } },
      }],
    }));

    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/adventure-document")) {
        return new Response(JSON.stringify({ id: "d1", revision: 1, title: doc.adventure.title, document: doc }));
      }
      if (url === "/api/author/adventure-assistant/messages") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { node_id: string; graph_edit: { request_id: string } };
        return new Response(JSON.stringify({
          message: "ok",
          node_id: body.node_id,
          base_revision: 1,
          graph_edit: {
            request_id: body.graph_edit.request_id,
            snapshot: "snap-1",
            status: "needs_clarification",
            node_id: body.node_id,
            turn: 1,
            changes: [],
            dependencies: [],
            conflicts: [{
              code: "missing_transition",
              key: `scene:${body.node_id}:approach:ap_new:success`,
              message: "Нужен переход.",
              action: "add_transition",
              entity: { node_id: body.node_id, approach_id: "ap_new", outcome: "success" },
              details: {},
              allowed: {
                actions: [{ node_id: body.node_id, approach_id: "ap_new", outcomes: ["success"] }],
                outcomes: ["success"],
                targets: [{ node_id: endingTarget, turn: 2, kind: "ending" }, { node_id: secondTarget, turn: 2, kind: "ending" }],
              },
            }],
            questions: [],
            issues: [],
            operations: [],
          },
        }));
      }
      return new Response("{}", { status: 404 });
    }));

    renderProject("p1");
    fireEvent.click(await screen.findByRole("button", { name: "Восстановить" }));
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));
    const panel = await screen.findByRole("region", { name: "Проверка связей узла" });
    expect((within(panel).getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_ap_new_success");
  });

  it("warns visibly when sessionStorage backup fails and lets the author copy raw editor text", async () => {
    stubServer(structuredClone(baseDoc));
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    renderProject("p1");
    await screen.findByText(/Исходная ревизия 1/);
    // Clean state has no storage failure warning
    expect(screen.queryByRole("alert")).toBeNull();

    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Quota exceeded", "QuotaExceededError");
    });

    fireEvent.click(screen.getAllByRole("button", { name: /^\[Сцена\]/ })[0]);
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const textarea = screen.getByLabelText("JSON узла") as HTMLTextAreaElement;
    const raw = textarea.value.replace('"title":', '"title":') + " ";
    fireEvent.change(textarea, { target: { value: raw } });

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/sessionStorage|резервн/i);

    fireEvent.click(screen.getByRole("button", { name: "Скопировать текст" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(raw));
    expect(await screen.findByText(/Текст скопирован/)).toBeTruthy();

    // Resetting back to clean state removes the storage warning
    fireEvent.click(screen.getByRole("button", { name: "Сбросить к узлу" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("preserves local edits, raw T, and manual answers on 409 conflict without auto-retrying or adopting conflictRev", async () => {
    const doc1 = structuredClone(baseDoc);
    const doc2 = structuredClone(baseDoc);
    const scene2 = doc2.adventure.turns[1].nodes[0];
    if (scene2.kind === "scene") scene2.objective = "Сохранено в другой вкладке";

    let serverRevision = 1;
    let serverDoc = doc1;
    const putExpectedRevisions: number[] = [];

    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/adventure-document") && method === "GET") {
        return new Response(JSON.stringify({ id: "d1", revision: serverRevision, title: serverDoc.adventure.title, document: serverDoc }));
      }
      if (url.endsWith("/adventure-document") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { expected_revision: number; document: AdventureDocumentV2 };
        putExpectedRevisions.push(body.expected_revision);
        return new Response(
          JSON.stringify({ detail: { message: "Проект уже обновлён (сохранена ревизия 2).", current_revision: 2 } }),
          { status: 409 },
        );
      }
      if (url === "/api/author/adventure-assistant/messages" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { node_id: string; graph_edit: { request_id: string } };
        const endingTarget = doc1.adventure.turns.at(-1)!.nodes[0]?.id ?? "n_end";
        const secondTarget = doc1.adventure.turns.at(-1)!.nodes[1]?.id ?? endingTarget;
        return new Response(JSON.stringify({
          message: "ok",
          node_id: body.node_id,
          base_revision: 1,
          graph_edit: {
            request_id: body.graph_edit.request_id,
            snapshot: "snap-409",
            status: "needs_clarification",
            node_id: body.node_id,
            turn: 1,
            changes: [],
            dependencies: [],
            conflicts: [{
              code: "missing_transition",
              key: `scene:${body.node_id}:approach:ap_new:success`,
              message: "Нужен переход.",
              action: "add_transition",
              entity: { node_id: body.node_id, approach_id: "ap_new", outcome: "success" },
              details: {},
              allowed: {
                actions: [{ node_id: body.node_id, approach_id: "ap_new", outcomes: ["success"] }],
                outcomes: ["success"],
                targets: [{ node_id: endingTarget, turn: 2, kind: "ending" }, { node_id: secondTarget, turn: 2, kind: "ending" }],
              },
            }],
            questions: [],
            issues: [],
            operations: [],
          },
        }));
      }
      return new Response("{}", { status: 404 });
    }));

    renderProject("p1");
    await editFirstSceneObjective("Локальная правка в первой вкладке");

    // Also add raw T draft + manual answer on the same scene
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const rawT = (screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value + " ";
    fireEvent.change(screen.getByLabelText("JSON узла"), { target: { value: rawT } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));
    const panel = await screen.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.change(within(panel).getByLabelText("ID перехода"), { target: { value: "t_keep_on_409" } });

    // Another tab saved rev 2 -> PUT fails with 409
    serverRevision = 2;
    serverDoc = doc2;
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Сохранена ревизия 2");
    expect(screen.getByText(/Исходная ревизия 1/)).toBeTruthy();
    expect(putExpectedRevisions).toEqual([1]);

    // Local raw T, manual answers, applied doc, and backup stay intact
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawT);
    expect((within(panel).getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_keep_on_409");
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toContain("Локальная правка в первой вкладке");
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toContain("t_keep_on_409");

    // Second save click MUST still send expected_revision: 1, NEVER 2
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await waitFor(() => expect(putExpectedRevisions).toEqual([1, 1]));

    // Explicit reload action fetches rev 2 and only then adopts it (discarding applied edits)
    fireEvent.click(screen.getByRole("button", { name: "Загрузить ревизию 2 вместо применённых правок" }));
    await screen.findByText(/Исходная ревизия 2/);
    fireEvent.click(screen.getByRole("tab", { name: "Сцена и задача" }));
    expect((screen.getByLabelText("Ближайшая задача узла") as HTMLInputElement).value).toBe("Сохранено в другой вкладке");
  });

  it("shows server 422 validation issue paths, keeps local state and backup, and allows retrying after fix", async () => {
    const doc = structuredClone(baseDoc);
    let fail422 = true;
    const putExpectedRevisions: number[] = [];

    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/adventure-document") && method === "GET") {
        return new Response(JSON.stringify({ id: "d1", revision: 1, title: doc.adventure.title, document: doc }));
      }
      if (url.endsWith("/adventure-document") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { expected_revision: number; document: AdventureDocumentV2 };
        putExpectedRevisions.push(body.expected_revision);
        if (fail422) {
          return new Response(
            JSON.stringify({
              detail: {
                message: "Ошибка проверки приключения",
                issues: [{ path: "adventure.transitions[0].to_node_id", message: "Неизвестный узел назначения" }],
              },
            }),
            { status: 422 },
          );
        }
        return new Response(JSON.stringify({ id: "d1", revision: 2, title: body.document.adventure.title, document: body.document }));
      }
      return new Response("{}", { status: 404 });
    }));

    renderProject("p1");
    await editFirstSceneObjective("Правка до 422");
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const rawT = (screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value + " ";
    fireEvent.change(screen.getByLabelText("JSON узла"), { target: { value: rawT } });

    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Ошибка проверки приключения");
    expect(alert.textContent).toContain("adventure.transitions[0].to_node_id");
    expect(alert.textContent).toContain("Неизвестный узел назначения");

    // Local edits, raw T, and backup remain intact
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawT);
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toContain("Правка до 422");

    // Fix & retry succeeds
    fail422 = false;
    fireEvent.click(screen.getByRole("button", { name: "Сбросить к узлу" }));
    fireEvent.click(screen.getByRole("tab", { name: "Сцена и задача" }));
    fireEvent.change(screen.getByLabelText("Ближайшая задача узла"), { target: { value: "Исправленная правка" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Сохранена новая ревизия 2/);
    expect(putExpectedRevisions).toEqual([1, 1]);
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toBeNull();
  });

  it("adopts exact server revision and handles idempotent identical PUT without local +1", async () => {
    const doc = structuredClone(baseDoc);
    const putCalls: Array<{ expected_revision: number }> = [];
    let callIdx = 0;

    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/adventure-document") && method === "GET") {
        return new Response(JSON.stringify({ id: "d1", revision: 1, title: doc.adventure.title, document: doc }));
      }
      if (url.endsWith("/adventure-document") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { expected_revision: number; document: AdventureDocumentV2 };
        putCalls.push({ expected_revision: body.expected_revision });
        callIdx += 1;
        // First save returns non-sequential server revision 7; second save is idempotent identical PUT returning 7 again.
        return new Response(JSON.stringify({ id: "d1", revision: 7, title: body.document.adventure.title, document: body.document }));
      }
      return new Response("{}", { status: 404 });
    }));

    renderProject("p1");
    await editFirstSceneObjective("Первое сохранение");
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Исходная ревизия 7/);
    expect(screen.getByText(/Сохранена новая ревизия 7/)).toBeTruthy();
    expect(putCalls).toEqual([{ expected_revision: 1 }]);
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toBeNull();

    // Second save sends expected_revision: 7 and handles idempotent 200 with revision: 7
    fireEvent.change(screen.getByLabelText("Ближайшая задача узла"), { target: { value: "Повторное сохранение" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Сохранена новая ревизия 7/);
    expect(putCalls).toEqual([{ expected_revision: 1 }, { expected_revision: 7 }]);
    expect(screen.getByText(/Исходная ревизия 7/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Сохранить ревизию" })).toHaveProperty("disabled", true);
    expect(sessionStorage.getItem(unsavedBackupKey("p1"))).toBeNull();
  });

  it("keeps stale node draft blocked with persisted base after 409 reload and recovery without blocking other scenes", async () => {
    const doc1 = structuredClone(baseDoc);
    const sceneA = doc1.adventure.turns[1].nodes[0];
    const sceneB = doc1.adventure.turns[2].nodes.find((node) => node.kind === "scene" && node.id === "n2_archive_detour")!;
    const endingTarget = doc1.adventure.turns.at(-1)!.nodes[0]?.id ?? "n_end";

    const doc2 = structuredClone(doc1);
    const sceneA2 = doc2.adventure.turns[1].nodes[0];
    if (sceneA2.kind === "scene") sceneA2.objective = "Серверная правка ревизии 2";

    let serverRevision = 1;
    let serverDoc = doc1;
    const putBodies: unknown[] = [];
    const assistantRequests: Array<{ node_id: string; mode: string; revision: number }> = [];

    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/adventure-document") && method === "GET") {
        return new Response(JSON.stringify({ id: "d1", revision: serverRevision, title: serverDoc.adventure.title, document: serverDoc }));
      }
      if (url.endsWith("/adventure-document") && method === "PUT") {
        putBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return new Response(
          JSON.stringify({ detail: { message: "Проект уже обновлён (сохранена ревизия 2).", current_revision: 2 } }),
          { status: 409 },
        );
      }
      if (url === "/api/author/adventure-assistant/messages" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          node_id: string;
          source: { base_revision?: number };
          graph_edit: { mode: string; request_id: string; expected_snapshot?: string };
        };
        assistantRequests.push({
          node_id: body.node_id,
          mode: body.graph_edit.mode,
          revision: body.source.base_revision ?? 0,
        });
        if (body.graph_edit.mode === "analyze") {
          return new Response(JSON.stringify({
            message: "ok",
            node_id: body.node_id,
            base_revision: body.source.base_revision ?? 0,
            graph_edit: {
              request_id: body.graph_edit.request_id,
              snapshot: `snap-${body.node_id}`,
              status: "needs_clarification",
              node_id: body.node_id,
              turn: 1,
              changes: [],
              dependencies: [],
              conflicts: [{
                code: "missing_transition",
                key: `scene:${body.node_id}:approach:ap_new:success`,
                message: "Нужен переход.",
                action: "add_transition",
                entity: { node_id: body.node_id, approach_id: "ap_new", outcome: "success" },
                details: {},
                allowed: {
                  actions: [{ node_id: body.node_id, approach_id: "ap_new", outcomes: ["success"] }],
                  outcomes: ["success"],
                  targets: [{ node_id: endingTarget, turn: 2, kind: "ending" }],
                },
              }],
              questions: [],
              issues: [],
              operations: [],
            },
          }));
        }
        return new Response(JSON.stringify({
          message: "ok",
          node_id: body.node_id,
          base_revision: body.source.base_revision ?? 0,
          graph_edit: {
            request_id: body.graph_edit.request_id,
            snapshot: body.graph_edit.expected_snapshot!,
            status: "ready",
            node_id: body.node_id,
            turn: 1,
            changes: [],
            dependencies: [],
            conflicts: [],
            questions: [],
            issues: [],
            operations: [],
            preview: { author: [], links: [{ path: "adventure.transitions", kind: "added", before: null, after: { id: "t_new" } }], total: [] },
            candidate_document: doc1 as never,
          },
        }));
      }
      return new Response("{}", { status: 404 });
    }));

    const view = renderProject("p1");
    await screen.findByText(/Исходная ревизия 1/);

    // 1. Draft sceneA JSON + obtain ready manual card
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const rawA = JSON.stringify({ ...sceneA, title: "Черновик сцены A (T)" }, null, 2);
    fireEvent.change(screen.getByLabelText("JSON узла"), { target: { value: rawA } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));
    const panelA = await screen.findByRole("region", { name: "Проверка связей узла" });
    fireEvent.click(within(panelA).getByRole("button", { name: "Проверить и показать изменения" }));
    await screen.findByRole("region", { name: "Предпросмотр правки графа" });

    // 2. Also draft sceneB JSON (untouched by rev 2)
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneB.title}`) }));
    const rawB = JSON.stringify({ ...sceneB, title: "Черновик сцены Б" }, null, 2);
    fireEvent.change(screen.getByLabelText("JSON узла"), { target: { value: rawB } });

    // 3. Edit opening node so Save is enabled, then hit 409 against rev 2 (which updated sceneA)
    fireEvent.click(screen.getAllByRole("button", { name: /^\[Завязка\]/ })[0]);
    fireEvent.click(screen.getByRole("tab", { name: "Поля узла" }));
    fireEvent.change(screen.getByLabelText("Название узла"), { target: { value: "Локальная завязка" } });
    serverRevision = 2;
    serverDoc = doc2;
    fireEvent.click(screen.getByRole("button", { name: "Сохранить ревизию" }));
    await screen.findByText(/Сохранена ревизия 2/);

    // 4. Explicit reload after 409
    const callsBeforeReload = assistantRequests.length;
    fireEvent.click(screen.getByRole("button", { name: "Загрузить ревизию 2 вместо применённых правок" }));
    await screen.findByText(/Исходная ревизия 2/);

    // 5. Return to sceneA JSON: raw T preserved, prior ready card NOT revived, apply & analyze gated
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawA);
    expect(screen.getByText(/Исходный JSON изменился/)).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Предпросмотр правки графа" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Применить всё" })).toBeNull();
    const applyBtn = screen.getByRole("button", { name: "Применить JSON" });
    const checkBtn = screen.getByRole("button", { name: "Проверить связи" });
    expect(applyBtn).toHaveProperty("disabled", true);
    expect(checkBtn).toHaveProperty("disabled", true);
    checkBtn.removeAttribute("disabled");
    fireEvent.click(checkBtn);
    applyBtn.removeAttribute("disabled");
    fireEvent.click(applyBtn);
    expect(assistantRequests).toHaveLength(callsBeforeReload);
    expect(putBodies).toHaveLength(1);

    // 6. Reload project and restore backup: draft.base MUST still persist so sceneA remains stale
    view.unmount();
    renderProject("p1");
    fireEvent.click(await screen.findByRole("button", { name: "Восстановить" }));
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawA);
    expect(screen.getByText(/Исходный JSON изменился/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Применить JSON" })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "Проверить связи" })).toHaveProperty("disabled", true);

    // 7. sceneB has matching base in rev 2 so it is NOT blocked
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneB.title}`) }));
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toBe(rawB);
    expect(screen.queryByText(/Исходный JSON изменился/)).toBeNull();
    expect(screen.getByRole("button", { name: "Применить JSON" })).toHaveProperty("disabled", false);
    expect(screen.getByRole("button", { name: "Проверить связи" })).toHaveProperty("disabled", false);
    fireEvent.click(screen.getByRole("button", { name: "Проверить связи" }));
    await waitFor(() => expect(assistantRequests.length).toBe(callsBeforeReload + 1));
    expect(assistantRequests.at(-1)).toEqual({ node_id: sceneB.id, mode: "analyze", revision: 2 });

    // 8. Explicit discard on sceneA clears stale state and shows rev 2 node
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`\\[Сцена\\] ${sceneA.title}`) }));
    fireEvent.click(screen.getByRole("button", { name: "Сбросить к узлу" }));
    expect(screen.queryByText(/Исходный JSON изменился/)).toBeNull();
    expect((screen.getByLabelText("JSON узла") as HTMLTextAreaElement).value).toContain("Серверная правка ревизии 2");
  });
});
