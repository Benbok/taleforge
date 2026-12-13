import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render as renderComponent, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ScenarioChat from "./ScenarioChat";
import { useGame } from "../stores/game";
import { useSession } from "../stores/session";
import type { ScenarioStatePayload } from "../lib/types";

globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as never;

vi.mock("../components/Header", () => ({ default: ({ children }: { children: React.ReactNode }) => <header>{children}</header> }));
vi.mock("../components/ConnectionBanner", () => ({ default: () => null }));
vi.mock("./SessionControls", () => ({ default: () => null }));

function render(ui: React.ReactElement, query = new QueryClient()) {
  query.setQueryData(["voice"], { enabled: false });
  return renderComponent(ui, { wrapper: ({ children }) => <QueryClientProvider client={query}>{children}</QueryClientProvider> });
}

function mockMicrophone() {
  const release = vi.fn();
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop: release }] }) } });
  vi.stubGlobal("MediaRecorder", class {
    static isTypeSupported() { return true; }
    mimeType = "audio/webm";
    state = "inactive";
    onstop?: () => void;
    ondataavailable?: (event: { data: Blob }) => void;
    start() { this.state = "recording"; }
    stop() {
      this.state = "inactive";
      this.ondataavailable?.({ data: new Blob(["microphone audio"]) });
      this.onstop?.();
    }
  });
  return release;
}

function baseScenario(overrides: Partial<ScenarioStatePayload> = {}): ScenarioStatePayload {
  return {
    session_id: "ss_1",
    status: "active",
    round_number: 1,
    round_kind: "turn",
    party_name: null,
    phase: "collecting",
    server_now: new Date().toISOString(),
    deadline_at: new Date(Date.now() + 30_000).toISOString(),
    turns_played: 0,
    collect_duration_sec: 60,
    voting_duration_sec: 60,
    roll_duration_sec: 60,
    is_participant: true,
    participants_count: 2,
    submitted_count: 0,
    voted_count: 0,
    my_entry: {
      draft_text: "",
      submitted_text: null,
      submitted: false,
      vote_card_id: null,
      voted: false,
    },
    cards: [],
    selected_card_id: null,
    selected_user_id: null,
    can_roll: false,
    decision: null,
    roll_result: null,
    ending_id: null,
    ending_title: null,
    ending_description: null,
    ending_kind: null,
    situation: { id: "sealed_tomb", title: "Как открыть печать", description: "Исследуйте склеп." },
    location: { id: "hall", title: "Зал Мёртвых", description: "Герб над проходом.", features: [] },
    passages: [{ id: "east_corridor", title: "Восточный коридор", description: "Узкий проход.", to_location_id: "crypt", to_location_title: "Восточная крипта", open: true }],
    revealed_clues: [],
    public_facts: [],
    npcs: [],
    inventories: {},
    ...overrides,
  };
}

function setupStore(scenario: ScenarioStatePayload | null, send = vi.fn()) {
  useGame.getState().reset();
  useGame.setState({
    socket: { send } as never,
    snapshot: {
      protocol: 1,
      campaign: { id: "c1", name: "Склеп Давоса", status: "active", public_intro: "Вход", ruleset_id: "universal" },
      session: { id: "gs_1", started_at: new Date().toISOString() },
      me: { user_id: "u1", seat_id: "s1", role: "player", is_owner: false, stand_in_for: [] },
      replay: false,
      collect_window_sec: 60,
    },
    scenario,
  });
  return send;
}

const dialogMethods = ["showModal", "close"].map((key) =>
  [key, Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, key)] as const,
);

describe("ScenarioChat", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    for (const [key, descriptor] of dialogMethods) {
      if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, key, descriptor);
      else Reflect.deleteProperty(HTMLDialogElement.prototype, key);
    }
    useGame.getState().reset();
    useSession.setState({ user: null });
    vi.useRealTimers();
  });

  beforeEach(() => {
    useGame.getState().reset();
    useSession.setState({ user: null });
  });

  it("shows one phase countdown and switches to amber at ten seconds", () => {
    vi.useFakeTimers();
    const scenario = baseScenario({ deadline_at: new Date(Date.now() + 11_000).toISOString() });
    setupStore(scenario);
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);

    const timer = screen.getByRole("timer", { name: "До конца сбора заявок" });
    expect(timer.textContent).toBe("00:11");
    expect(timer.classList.contains("text-warn")).toBe(false);
    act(() => vi.advanceTimersByTime(1_000));
    expect(timer.textContent).toBe("00:10");
    expect(timer.classList.contains("text-warn")).toBe(true);

    for (const [phase, label] of [["voting", "До конца голосования"], ["awaiting_roll", "До автоброска"]] as const) {
      act(() => useGame.setState({ scenario: { ...scenario, phase } }));
      expect(screen.getAllByRole("timer")).toHaveLength(1);
      expect(screen.getByRole("timer", { name: label }).textContent).toBe("00:10");
    }

    act(() => vi.advanceTimersByTime(10_000));
    expect(screen.queryByRole("timer")).toBeNull();
    expect(screen.getByText("Время вышло")).toBeTruthy();
    act(() => useGame.setState({ scenario: { ...scenario, phase: "deciding", deadline_at: null } }));
    expect(screen.queryByRole("timer")).toBeNull();
    expect(screen.getByText("Решение мастера")).toBeTruthy();
  });

  it("opens the session party, switches to another player's hero and keeps the draft on close", async () => {
    Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value: function (this: HTMLDialogElement) { this.setAttribute("open", ""); } });
    Object.defineProperty(HTMLDialogElement.prototype, "close", { configurable: true, value: function (this: HTMLDialogElement) { this.removeAttribute("open"); } });
    setupStore(baseScenario({ party_name: "Клинки Зари" }));
    const first = { id: "ch1", seat_id: "s1", name: "Эрик", status: "active", level: 2, hp: 8, hp_max: 12, dead: false };
    const second = { id: "ch2", seat_id: "s2", name: "Лира", status: "active", level: 3, hp: 9, hp_max: 14, dead: false,
      public_bio: "Следопыт из северных земель" };
    useGame.setState({
      heroes: { ch1: first, ch2: second },
      seats: [
        { id: "s1", role: "player", occupant_type: "human", position: 1, user_name: "Артём", presence: "online" },
        { id: "s2", role: "player", occupant_type: "human", position: 2, user_name: "Лена", presence: "online" },
      ],
    });
    const fetcher = vi.fn(async (path: string) => {
      const hero = [first, second].find(({ id }) => path.endsWith(`/${id}`));
      return new Response(JSON.stringify(hero ? {
        ...hero, level: String(hero.level), hp: String(hero.hp), derived: { hp_max: String(hero.hp_max) },
        sheet: { rules_version: "universal.v1", description: {
          identity: hero.id === first.id ? "Проводник экспедиции" : "Говорит с духами леса",
        } },
      } : {}));
    });
    vi.stubGlobal("fetch", fetcher);
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);

    const draft = screen.getByPlaceholderText(/Опишите действие группы/i) as HTMLTextAreaElement;
    fireEvent.change(draft, { target: { value: "Осмотреть проход" } });
    const trigger = screen.getByRole("button", { name: /^Отряд/ });
    trigger.focus();
    fireEvent.click(trigger);
    const party = screen.getByRole("dialog", { name: "Клинки Зари" });
    expect(await within(party).findByText("Проводник экспедиции")).toBeTruthy();
    fireEvent.click(within(party).getByRole("button", { name: /Лира.*Лена/ }));
    expect(await within(party).findByText("Говорит с духами леса")).toBeTruthy();
    const card = within(party).getByRole("region", { name: "Сохранённая карточка" });
    expect(within(card).getByRole("heading", { name: "Лира" })).toBeTruthy();
    fireEvent.click(within(party).getByRole("button", { name: "Закрыть отряд" }));
    expect(screen.queryByRole("dialog", { name: "Клинки Зари" })).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(draft.value).toBe("Осмотреть проход");
  });

  it("hides map button/quick actions/old composer and submits scenario proposal", () => {
    const send = setupStore(baseScenario({ my_entry: { draft_text: "Мой черновик", submitted_text: null, submitted: false, vote_card_id: null, voted: false } }));
    render(
      <MemoryRouter>
        <ScenarioChat campaignId="c1" />
      </MemoryRouter>,
    );

    expect(screen.queryByRole("button", { name: /Карта/i })).toBeNull();
    expect(screen.queryByText(/Быстрые действия/i)).toBeNull();

    const input = screen.getByPlaceholderText(/Опишите действие группы/i) as HTMLTextAreaElement;
    expect(input.value).toBe("Мой черновик");
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(send).toHaveBeenCalledWith("scenario.proposal.submit", { round_number: 1, text: "Мой черновик" });
  });

  it("shows cards in voting and roll button only to winning author", () => {
    const voting = baseScenario({
      phase: "voting",
      cards: [
        { card_id: "c_u1", user_id: "u1", seat_id: "s1", user_name: "Arty", character_id: "ch1", character_name: "Эрик", text: "Прочесть герб", votes: 0 },
        { card_id: "c_u2", user_id: "u2", seat_id: "s2", user_name: "Bob", character_id: "ch2", character_name: "Лира", text: "Идти в крипту", votes: 0 },
      ],
    });
    const send = setupStore(voting);
    const { rerender } = render(
      <MemoryRouter>
        <ScenarioChat campaignId="c1" />
      </MemoryRouter>,
    );

    expect(screen.getByText("Прочесть герб")).toBeTruthy();
    expect(screen.getByText("Идти в крипту")).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: "Голосовать" })[0]);
    expect(send).toHaveBeenCalledWith("scenario.vote.cast", { round_number: 1, card_id: "c_u1" });

    const myCard = screen.getByText("Прочесть герб").closest("article")!;
    const otherCard = screen.getByText("Идти в крипту").closest("article")!;
    expect(within(myCard).getByText("Голосов: 0")).toBeTruthy();
    act(() => useGame.getState().apply({
      type: "scenario.state", campaign_id: "c1", seq: null,
      payload: { ...voting, voted_count: 1, cards: voting.cards.map(card => ({ ...card, votes: card.card_id === "c_u1" ? 1 : 0 })) },
    }));
    expect(within(myCard).getByText("Голосов: 1")).toBeTruthy();
    expect(within(otherCard).getByText("Голосов: 0")).toBeTruthy();

    // Non-winner sees waiting message, no roll button.
    useGame.getState().apply({
      type: "scenario.state",
      campaign_id: "c1",
      seq: null,
      payload: baseScenario({
        phase: "awaiting_roll",
        can_roll: false,
        decision: { kind: "check", action_summary: "Прочесть герб", actor_name: "Лира", trait: "wis", difficulty: 12, risk: "Шум" },
      }),
    });
    rerender(
      <MemoryRouter>
        <ScenarioChat campaignId="c1" />
      </MemoryRouter>,
    );
    expect(screen.queryByRole("button", { name: /Бросить кубик/i })).toBeNull();
    expect(screen.getByText(/Ожидаем бросок автора/i)).toBeTruthy();

    // Winner sees roll button and triggers scenario.roll.request.
    useGame.getState().apply({
      type: "scenario.state",
      campaign_id: "c1",
      seq: null,
      payload: baseScenario({
        round_number: 2,
        phase: "awaiting_roll",
        can_roll: true,
        decision: { kind: "check", action_summary: "Прочесть герб", actor_name: "Эрик", trait: "wis", difficulty: 12, risk: "Шум" },
      }),
    });
    rerender(
      <MemoryRouter>
        <ScenarioChat campaignId="c1" />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Бросить кубик/i }));
    expect(send).toHaveBeenCalledWith("scenario.roll.request", { round_number: 2 });
  });

  it("sends typing and clearing immediately before the collection deadline", () => {
    const send = setupStore(baseScenario({ deadline_at: new Date(Date.now() + 200).toISOString() }));
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);
    const input = screen.getByPlaceholderText(/Опишите действие группы/i);
    fireEvent.change(input, { target: { value: "Прочесть герб" } });
    expect(send).toHaveBeenLastCalledWith("scenario.draft.save", { round_number: 1, text: "Прочесть герб" });
    fireEvent.change(input, { target: { value: "" } });
    expect(send).toHaveBeenLastCalledWith("scenario.draft.save", { round_number: 1, text: "" });
  });

  it("appends dictation to the editable draft and ignores a transcript after the round changes", async () => {
    const send = setupStore(baseScenario());
    const release = mockMicrophone();
    const now = vi.spyOn(Date, "now");
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json({ enabled: true }))
      .mockResolvedValueOnce(Response.json({ text: "Изучаю герб." }));
    vi.stubGlobal("fetch", fetch);
    const query = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderComponent(<QueryClientProvider client={query}><MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter></QueryClientProvider>);

    const draft = screen.getByPlaceholderText(/Опишите действие группы/) as HTMLTextAreaElement;
    const record = async () => {
      fireEvent.click(await screen.findByRole("button", { name: "Диктовать" }));
      const stop = await screen.findByRole("button", { name: "Остановить запись" });
      now.mockReturnValue(Date.now() + 1000);
      fireEvent.click(stop);
    };
    fireEvent.change(draft, { target: { value: "Подхожу к двери." } });
    await record();
    await waitFor(() => expect(draft.value).toBe("Подхожу к двери. Изучаю герб."));
    expect(fetch).toHaveBeenCalledWith("/api/campaigns/c1/voice/transcribe", expect.objectContaining({ method: "POST" }));
    expect(release).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenLastCalledWith("scenario.draft.save", { round_number: 1, text: draft.value });
    expect(send).not.toHaveBeenCalledWith("scenario.proposal.submit", expect.anything());

    let finish!: (response: Response) => void;
    fetch.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    await record();
    act(() => useGame.setState({ scenario: baseScenario({ round_number: 2 }) }));
    await act(async () => finish(Response.json({ text: "Запись прошлого хода." })));
    expect(draft.value).toBe("");
    expect(send).not.toHaveBeenCalledWith("scenario.draft.save", { round_number: 2, text: expect.anything() });
  });

  it("shows the server's d20 result during resolution", () => {
    setupStore(baseScenario({ phase: "resolving", roll_result: {
      natural: 8, modifier: -2, total: 6, difficulty: 12, success: false, trait: "wis", auto_rolled: true,
    } }));
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);
    const card = within(screen.getByRole("region", { name: "Результат броска d20" }));
    expect(card.getByText("8")).toBeTruthy();
    expect(card.getByText("−2")).toBeTruthy();
    expect(card.getByText("Провал")).toBeTruthy();
    expect(card.getByText("Автобросок")).toBeTruthy();
  });

  it("automatically plays the enabled voice of a freshly published turn", async () => {
    const play = vi.fn(async () => {});
    vi.stubGlobal("Audio", class { play = play; pause = vi.fn(); });
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL() { return "blob:turn-fresh"; }
    });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => url.endsWith("/voice/turn-fresh")
      ? new Response("audio", { headers: { "Content-Type": "audio/ogg" } })
      : Response.json({ settings: { tts_enabled: true } })));
    setupStore(baseScenario());
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);
    const text = { id: "fresh-turn", seq: 7, kind: "narration", seat_id: null, author: null,
      content: "Факел гаснет.", created_at: new Date().toISOString(), whisper: false,
      data: { journal: [{ role: "narration", text: "Факел гаснет." }] } } as const;
    const receive = (payload: unknown) => act(() => useGame.getState().apply({
      type: "message.new", seq: 7, campaign_id: "c1", payload: payload as never,
    }));
    receive(text);
    expect(screen.getByText("Факел гаснет.")).toBeTruthy();
    expect(play).not.toHaveBeenCalled();
    receive({ ...text, data: { ...text.data, voices: [{ id: "turn-fresh", mime: "audio/ogg", duration: 2 }], voice_parts: 1 } });
    await waitFor(() => expect(play).toHaveBeenCalledTimes(1));
  });

  it("voices the full turn text on demand for replayed history, hides revoice from players, and keeps playback per-user", async () => {
    useSession.setState({ user: { id: "u_player", name: "Игрок", platform_role: "player" } as never });
    const playMock = vi.fn(async () => {});
    vi.stubGlobal("Audio", class {
      currentTime = 0;
      ended = false;
      play = playMock;
      pause = vi.fn();
    });
    const current = baseScenario({ round_kind: "intro" });
    setupStore(current);
    const fetch = vi.fn(async (url: string, init?: RequestInit) => new Response(JSON.stringify(
      init?.method === "POST"
        ? { status: "started" }
        : url.includes("/voice/")
          ? {}
          : { settings: { tts_enabled: true } },
    ), { headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetch);
    const openingMsg = {
      id: "opening", seq: 2, kind: "narration" as const, seat_id: null, author: null, content: "Звякнула цепь.\n\nСторож Илар: Проходите, путники.\n\nКак записать ваш отряд?",
      whisper: false, created_at: null, fresh: false, data: {
        journal: [
          { role: "narration", text: "Звякнула цепь." },
          { role: "npc", speaker: "Сторож Илар", text: "Проходите, путники." },
          { role: "master", text: "Как записать ваш отряд?", action: "name" },
        ],
      } as never,
    };
    useGame.setState({ messages: [openingMsg] });
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>, new QueryClient({ defaultOptions: { queries: { retry: false } } }));
    const stage = within(screen.getByRole("region", { name: "Сцена текущего хода" }));
    const sceneInfo = within(screen.getByRole("complementary", { name: "Сведения сцены" }));
    const panel = within(screen.getByRole("region", { name: "Панель хода группы" }));
    expect(sceneInfo.getByText("Зал Мёртвых")).toBeTruthy();
    expect(stage.getByText("Звякнула цепь.")).toBeTruthy();
    expect(stage.getByText("Сторож Илар")).toBeTruthy();
    expect(stage.getByText("Проходите, путники.")).toBeTruthy();
    expect(stage.getByText("Как записать ваш отряд?")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Далее/ })).toBeNull();

    // Only one full-turn voice button exists inside the stage view
    const voiceBtns = await stage.findAllByRole("button", { name: "Озвучить весь ход" });
    expect(voiceBtns).toHaveLength(1);

    // An audio update for a historical message must not start playback.
    const { fresh: _fresh, ...published } = openingMsg;
    act(() => useGame.getState().apply({
      type: "message.new", campaign_id: "c1", seq: published.seq,
      payload: {
        ...published,
        state: null,
        data: {
          ...(published.data as object),
          voices: [{ id: "clip_other", mime: "audio/ogg", duration: 4 }],
          voice_parts: 1,
        },
      },
    }));
    expect(useGame.getState().messages[0].fresh).toBe(false);
    expect(stage.getByText("Озвучка хода")).toBeTruthy();
    expect(playMock).not.toHaveBeenCalled();
    // Player role must NOT see Переозвучить button
    expect(stage.queryByRole("button", { name: /Переозвучить/i })).toBeNull();

    // Reset to unvoiced, click Озвучить весь ход as this user -> autoPlay becomes active on arrival
    act(() => useGame.setState({ messages: [openingMsg] }));
    fireEvent.click(await stage.findByRole("button", { name: "Озвучить весь ход" }));
    await waitFor(() =>
      expect(fetch).toHaveBeenCalledWith(
        "/api/campaigns/c1/messages/opening/voice",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    expect(stage.getByRole("button", { name: "Готовим озвучку хода" })).toBeTruthy();

    // Switch to admin user -> revoice button is visible (disabled while pending, enabled when ready)
    act(() => useSession.setState({ user: { id: "u_admin", name: "Админ", platform_role: "admin" } as never }));
    act(() =>
      useGame.setState({
        messages: [
          {
            ...openingMsg,
            data: {
              ...(openingMsg.data as object),
              voices: [{ id: "clip_1", mime: "audio/ogg", duration: 4 }],
              voice_parts: 2,
            } as never,
          },
        ],
      }),
    );
    expect(stage.getByText("Озвучка хода")).toBeTruthy();
    expect(
      (stage.getByRole("button", { name: "Переозвучка недоступна во время подготовки" }) as HTMLButtonElement).disabled,
    ).toBe(true);

    // Finish remaining part and trigger re-voice (?force=true)
    act(() =>
      useGame.setState({
        messages: [
          {
            ...openingMsg,
            data: {
              ...(openingMsg.data as object),
              voices: [
                { id: "clip_1", mime: "audio/ogg", duration: 4 },
                { id: "clip_2", mime: "audio/ogg", duration: 4 },
              ],
              voice_parts: 2,
            } as never,
          },
        ],
      }),
    );
    const revoiceBtn = stage.getByRole("button", { name: "Переозвучить весь ход" }) as HTMLButtonElement;
    expect(revoiceBtn.disabled).toBe(false);
    fireEvent.click(revoiceBtn);
    await waitFor(() =>
      expect(fetch).toHaveBeenCalledWith(
        "/api/campaigns/c1/messages/opening/voice?force=true",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    expect(stage.getByRole("button", { name: "Переозвучиваем ход" })).toBeTruthy();

    act(() =>
      useGame.setState({
        messages: [
          {
            ...openingMsg,
            data: {
              ...(openingMsg.data as object),
              voices: [{ id: "clip_3", mime: "audio/ogg", duration: 5 }],
              voice_parts: 1,
            } as never,
          },
        ],
      }),
    );
    expect(stage.getByText("Озвучка хода")).toBeTruthy();

    // Toggle mobile fullscreen: hides sidebar info & chrome on mobile, keeping only Stage + Turn panel
    const fsBtn = stage.getByRole("button", { name: "Открыть сцену на весь экран" });
    fireEvent.click(fsBtn);
    expect(sceneInfo.getByText("Зал Мёртвых").closest("aside")?.className).toContain("hidden");
    expect(panel.getByText(/Название команды/)).toBeTruthy();
    const collapseBtn = stage.getByRole("button", { name: "Свернуть сцену" });
    fireEvent.click(collapseBtn);
    expect(sceneInfo.getByText("Зал Мёртвых").closest("aside")?.className).not.toContain("hidden");

    act(() => useGame.setState({ scenario: { ...current, phase: "voting" } }));
    expect(panel.getByText("Выберите название отряда.")).toBeTruthy();
    expect(sceneInfo.getByText("Зал Мёртвых")).toBeTruthy();
  });

  it("shows quest progress and moves a found clue into the task without duplicating it", () => {
    const clue = { id: "seal_order", title: "Подсказка герба", description: "Фигуры повторяют порядок печатей." };
    const task = { id: "open_tomb", title: "Открыть семейную усыпальницу", completed: false, evidence: [] };
    const progress = {
      id: "davos_quest", title: "Книга рода", active_task_id: task.id, active_task_number: 1,
      total_tasks: 1, tasks: [task],
    };
    const scenario = baseScenario({ quest_progress: progress });
    setupStore(scenario);
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);

    const sidebar = within(screen.getByRole("complementary", { name: "Сведения сцены" }));
    const quest = within(sidebar.getByRole("region", { name: "Ход квеста" }));
    expect(quest.getByText("Книга рода")).toBeTruthy();
    expect(quest.getByText("Этап 1 из 1")).toBeTruthy();
    expect(quest.getByText(task.title)).toBeTruthy();
    expect(sidebar.queryByText(clue.title)).toBeNull();

    act(() => useGame.setState({ scenario: {
      ...scenario,
      revealed_clues: [clue],
      quest_progress: { ...progress, tasks: [{ ...task, evidence: [{ kind: "clue", ...clue }] }] },
    } }));
    expect(quest.getByText(clue.title)).toBeTruthy();
    expect(sidebar.getAllByText(clue.title)).toHaveLength(1);
  });

  it("shows only the current turn scene in VN stage while keeping sidebar and turn panel visible", () => {
    const scenario = baseScenario({ phase: "presenting", scene_message_id: "current", scene_ready: false });
    const send = setupStore(scenario);
    const makeMessage = (id: string, seq: number, text: string) => ({
      id, seq, kind: "narration", seat_id: null, author: null, content: text, whisper: false, created_at: null,
      data: { slides: [{ role: "narration", text }] } as never,
    });
    useGame.setState({ messages: [
      makeMessage("previous", 1, "Прошлая сцена."),
      makeMessage("current", 2, "Новая сцена."),
    ] });
    const query = new QueryClient();
    query.setQueryData(["room", "c1"], { settings: { tts_enabled: false } });
    render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>, query);
    expect(screen.queryByText("Прошлая сцена.")).toBeNull();
    expect(screen.getByText("Новая сцена.")).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "Сведения сцены" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "К заявкам" }));
    expect(send).toHaveBeenCalledWith("scenario.scene.ready", { round_number: 1 });
    fireEvent.change(screen.getByPlaceholderText(/Опишите действие группы/), { target: { value: "Осмотреться" } });
    expect(send).toHaveBeenCalledWith("scenario.draft.save", { round_number: 1, text: "Осмотреться" });
    expect((screen.getByRole("button", { name: "Отправить" }) as HTMLButtonElement).disabled).toBe(true);
    act(() => useGame.setState({ scenario: { ...scenario, phase: "collecting", scene_ready: true } }));
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(send).toHaveBeenCalledWith("scenario.proposal.submit", { round_number: 1, text: "Осмотреться" });

    fireEvent.click(screen.getByRole("button", { name: "История" }));
    expect(screen.getByText("Прошлая сцена.")).toBeTruthy();
  });

  it("shows team-naming prompts in intro round and renders chosen party name", () => {
    const send = setupStore(baseScenario({ round_kind: "intro", phase: "collecting" }));
    const { rerender } = render(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);
    expect(screen.getByText("Вступление · Ход 0")).toBeTruthy();
    const input = screen.getByPlaceholderText(/Предложите название вашей команды/i);
    fireEvent.change(input, { target: { value: "Клинки Зари" } });
    fireEvent.click(screen.getByRole("button", { name: "Предложить название" }));
    expect(send).toHaveBeenCalledWith("scenario.proposal.submit", { round_number: 1, text: "Клинки Зари" });

    useGame.getState().apply({
      type: "scenario.state",
      campaign_id: "c1",
      seq: null,
      payload: baseScenario({ round_number: 2, round_kind: "turn", party_name: "Клинки Зари", phase: "collecting" }),
    });
    rerender(<MemoryRouter><ScenarioChat campaignId="c1" /></MemoryRouter>);
    expect(screen.getByText(/команда «Клинки Зари»/)).toBeTruthy();
  });

  it("shows turn number without denominator and epilogue without proposal window for v2", () => {
    setupStore(
      baseScenario({
        schema_version: 2,
        turn_number: 2,
        turns_played: 1,
        branch_title: "Обход через архив",
        objective: "Получите ключ у Миры",
      }),
    );
    const { rerender } = render(
      <MemoryRouter>
        <ScenarioChat campaignId="c1" />
      </MemoryRouter>,
    );

    expect(screen.getByText("Ход 2")).toBeTruthy();
    expect(screen.queryByText(/Ход 2 \//)).toBeNull();
    expect(screen.getByText("Обход через архив")).toBeTruthy();

    useGame.getState().apply({
      type: "scenario.state",
      campaign_id: "c1",
      seq: null,
      payload: baseScenario({
        schema_version: 2,
        turn_number: 3,
        turns_played: 2,
        status: "finished",
        phase: "completed",
        ending_id: "n3_ending_beacon",
        ending_title: "Огонь и колокол над рифами",
        ending_description: "Судно благополучно обходит отмель.",
      }),
    });
    rerender(
      <MemoryRouter>
        <ScenarioChat campaignId="c1" />
      </MemoryRouter>,
    );

    expect(screen.getByRole("heading", { name: "Огонь и колокол над рифами" })).toBeTruthy();
    expect(screen.getByText("Судно благополучно обходит отмель.")).toBeTruthy();
    expect(screen.queryByPlaceholderText(/Опишите действие группы/i)).toBeNull();
  });
});
