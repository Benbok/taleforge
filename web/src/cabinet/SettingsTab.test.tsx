import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { Room } from "../lib/campaign";
import SettingsTab from "./SettingsTab";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function room(ruleset_id: string): Room {
  return {
    id: "c1", name: "Кампания", status: "active", owner_id: "u", is_owner: true, my_seat_id: null, my_role: "master",
    pack_id: null, difficulty: "normal", party_size_recommended: 4, public_intro: "Афиша", ruleset_id,
    settings: {}, seats: [],
  } as unknown as Room;
}

function show(r: Room) {
  const fetch = vi.fn(async (_url: string, init?: RequestInit) => init?.method === "PATCH"
    ? Response.json(r)
    : Response.json({}, { status: 404 }));
  vi.stubGlobal("fetch", fetch);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>
    <SettingsTab room={r} onRoom={() => {}} />
  </MemoryRouter></QueryClientProvider>);
  return fetch;
}

const dormant = [/Сложность вызовов/, /Рост уровней/, /Случайности в пути/, /Время на ход в бою/, /Запретные темы/];
const removed = [/Название кампании/, /Публичная вводная/, /Наполнение мест/];

it("в универсальной кампании не показывает настройки, которые пока ничего не делают", () => {
  show(room("universal"));
  for (const label of [...dormant, ...removed, /Окно сбора реплик/]) expect(screen.queryByText(label)).toBeNull();
  expect(screen.queryByText(/Лимит расходов/)).toBeNull();
});

it("сохраняет доступ к настройкам старых правил", () => {
  show(room("dnd5e"));
  for (const label of dormant) expect(screen.getByText(label)).toBeTruthy();
  for (const label of removed) expect(screen.queryByText(label)).toBeNull();
});

function scenarioRoom(locked = false): Room {
  return {
    ...room("universal"), status: locked ? "active" : "lobby",
    settings: { collect_window_sec: 8 },
    scenario: { collect_duration_sec: 60, settings_locked: locked } as NonNullable<Room["scenario"]>,
  };
}

it("читает и сохраняет длительность таймера сценария", async () => {
  const fetch = show(scenarioRoom());
  expect(screen.queryByRole("heading", { name: "Анкета приключения и ожидания игроков" })).toBeNull();
  const timer = screen.getByRole("spinbutton", { name: /Окно сбора реплик/ }) as HTMLInputElement;
  expect(timer.value).toBe("60");
  fireEvent.change(timer, { target: { value: "45" } });
  fireEvent.click(screen.getByRole("button", { name: /Сохранить настройки стола/i }));
  await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/campaigns/c1", expect.objectContaining({
    method: "PATCH",
    body: JSON.stringify({ collect_duration_sec: 45 }),
  })));
});

it("разрешает изменить таймер в начатой партии", async () => {
  const fetch = show(scenarioRoom(true));
  const timer = screen.getByRole("spinbutton", { name: /Окно сбора реплик/ }) as HTMLInputElement;
  expect(timer.value).toBe("60");
  expect(timer.disabled).toBe(false);
  fireEvent.change(timer, { target: { value: "75" } });
  fireEvent.click(screen.getByRole("button", { name: /Сохранить настройки стола/i }));
  await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/campaigns/c1", expect.objectContaining({
    method: "PATCH",
    body: JSON.stringify({ collect_duration_sec: 75 }),
  })));
});
