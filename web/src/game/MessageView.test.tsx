import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render as rtlRender, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ChatMessage } from "../lib/types";
import { useGame } from "../stores/game";
import MessageView from "./MessageView";

// Голосовая кнопка читает настройки кампании, поэтому карточке нужен клиент запросов.
const render = (ui: React.ReactElement) =>
  rtlRender(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

const send = vi.fn();
beforeEach(() => {
  useGame.setState(useGame.getInitialState(), true);
  useGame.setState({ socket: { send } as never });
  send.mockReset();
});
afterEach(cleanup);

const failed: ChatMessage = {
  id: "m1",
  seq: 3,
  kind: "action",
  seat_id: "seat_me",
  author: "Пупкинатор",
  content: "Съешь ягоду, тебе станет лучше",
  whisper: false,
  created_at: null,
  state: "failed",
};

it("retries my unprocessed reply without retyping it", () => {
  render(<MessageView m={failed} who={{ seats: {}, heroBySeat: {}, mySeat: "seat_me" }} />);
  expect(screen.getByText("не обработано")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
  expect(send).toHaveBeenCalledWith("message.retry", { message_id: "m1" });
});

it("does not offer to retry someone else's reply", () => {
  render(<MessageView m={failed} who={{ seats: {}, heroBySeat: {}, mySeat: "seat_other" }} />);
  expect(screen.queryByRole("button", { name: "Повторить" })).toBeNull();
});

it('keeps an inline location link without adding a second location heading', () => {
  const message = { ...failed, kind: 'narration', whisper: true, scope: 'party', state: null,
    content: 'В [[gorge|Серой Глотке]] у тоннеля появился мост.', data: { location_ref: { id: 'gorge', name: 'Серая Глотка' } },
  } as ChatMessage;
  render(<MessageView m={message} who={{ seats: {}, heroBySeat: {}, mySeat: 'seat_me' }} />);
  expect(screen.queryByRole('button', { name: 'Серая Глотка' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Серой Глотке' })).toBeTruthy();
});

it("explains a transient provider failure and keeps the retry button", () => {
  const message = { ...failed, data: { action_failure: {
    category: "internal_error", code: "provider_error", message: "Провайдер модели не смог ответить.", retryable: true,
  } } } as ChatMessage;
  render(<MessageView m={message} who={{ seats: {}, heroBySeat: {}, mySeat: "seat_me" }} />);
  expect(screen.getByText("Провайдер модели не смог ответить.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy();
});

it("shows a handled technical refusal instead of a success checkmark", () => {
  const message = { ...failed, state: 'answered', data: { action_failure: {
    category: 'unsupported_capability', code: 'unsupported_duration',
    message: 'Длительные эффекты пока не поддерживаются движком. Ресурсы не потрачены.',
  } } } as ChatMessage;
  render(<MessageView m={message} who={{ seats: {}, heroBySeat: {}, mySeat: 'seat_me' }} />);
  expect(screen.getByRole('status').textContent).toContain('не поддерживаются движком');
  expect(screen.queryByText('✓')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Повторить' })).toBeNull();
});

it("renders master narration in a distinct chronicle card with master heading", () => {
  const narration = { id: "n1", seq: 1, kind: "narration", content: "Лязг приближающейся нежити...", whisper: false } as ChatMessage;
  render(<MessageView m={narration} who={{ seats: {}, heroBySeat: {}, mySeat: "seat_me" }} />);
  expect(screen.getByText("Мастер")).toBeTruthy();
  expect(screen.getByText("Лязг приближающейся нежити...")).toBeTruthy();
});

it("renders the journal in order with distinct names for NPC and master", () => {
  const message = {
    ...failed, kind: "narration", content: "Сводный текст", state: null,
    data: { journal: [
      { role: "narration", text: "Плита дрожит." },
      { role: "npc", speaker: "Сторож Илар", text: "Стойте." },
      { role: "master", text: "Что делает отряд?", action: "propose" },
    ] },
  } as ChatMessage;
  render(<MessageView m={message} who={{ seats: {}, heroBySeat: {}, mySeat: "seat_me" }} />);
  expect(screen.getByText("Плита дрожит.")).toBeTruthy();
  expect(screen.getByText("Сторож Илар")).toBeTruthy();
  expect(screen.getByText("Мастер · игрокам")).toBeTruthy();
  expect(screen.getByText("Что делает отряд?")).toBeTruthy();
  expect(screen.getByRole("article", { name: "Мастер · повествование" }).textContent).toContain("Плита дрожит.");
  expect(screen.getByRole("article", { name: "Сторож Илар" }).textContent).toContain("Стойте.");
  expect(screen.getByRole("article", { name: "Мастер · игрокам" }).textContent).toContain("Что делает отряд?");
  expect(screen.queryByText("Сводный текст")).toBeNull();
});

it("captions a player's own recording as a voice message, not as the master's narration voice", () => {
  const voice = { id: "v1", mime: "audio/webm", duration: 3 };
  const mine = { ...failed, state: null, data: { voice } } as ChatMessage;
  render(<MessageView m={mine} who={{ seats: {}, heroBySeat: {}, mySeat: "seat_me" }} />);
  expect(screen.getByText("Голосовое сообщение")).toBeTruthy();
  expect(screen.queryByText("Озвучка мастера")).toBeNull();
});

const who = { seats: {}, heroBySeat: {}, mySeat: "seat_me" };
const master = { ...failed, kind: "narration", state: null, content: "Серое утро.", created_at: "2026-10-29T10:00:00Z", data: {} } as ChatMessage;

function stubServer(settings: Record<string, unknown>, calls: string[]) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push(`${init?.method ?? "GET"} ${url}`);
    const body = init?.method === "POST" ? { status: "started" } : { id: "c1", settings };
    return new Response(JSON.stringify(body), { status: init?.method === "POST" ? 202 : 200, headers: { "content-type": "application/json" } });
  }));
}

it("offers to voice any finished master text when the text voice is on, old ones too", async () => {
  const calls: string[] = [];
  stubServer({ tts_enabled: true }, calls);
  useGame.setState({ snapshot: { campaign: { id: "c1" } } as never });
  render(<MessageView m={master} who={who} />);
  fireEvent.click(await screen.findByRole("button", { name: /Озвучить/ }));
  await screen.findByRole("button", { name: /Озвучиваем/ });
  expect(calls.filter((c) => c.startsWith("POST"))).toEqual(["POST /api/campaigns/c1/messages/m1/voice"]);
  vi.unstubAllGlobals();
});

it("shows no voice button while the text voice is off, for a draft, or for an already voiced text", async () => {
  const calls: string[] = [];
  useGame.setState({ snapshot: { campaign: { id: "c1" } } as never });
  stubServer({ tts_enabled: false }, calls);
  const off = render(<MessageView m={master} who={who} />);
  await vi.waitFor(() => expect(calls.length).toBeGreaterThan(0));
  expect(screen.queryByRole("button", { name: /Озвучить/ })).toBeNull();
  off.unmount();
  stubServer({ tts_enabled: true }, calls);
  render(<MessageView m={{ ...master, created_at: null }} who={who} />);
  await vi.waitFor(() => expect(calls.length).toBeGreaterThan(1));
  expect(screen.queryByRole("button", { name: /Озвучить/ })).toBeNull();
  vi.unstubAllGlobals();
});
