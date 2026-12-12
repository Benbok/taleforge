import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import type { Room } from "../lib/campaign";
import MasterVoiceSettings from "./MasterVoiceSettings";

vi.mock("../lib/api", () => ({ api: vi.fn() }));
afterEach(cleanup);

it("uses one switch, source and voice for master narration", async () => {
  const off = { id: "c1", settings: { tts_enabled: false } } as Room;
  const on = { ...off, settings: { tts_enabled: true, tts_provider: "gemini", tts_voice: "Kore" } };
  vi.mocked(api).mockResolvedValueOnce(on).mockResolvedValueOnce(off);
  const onRoom = vi.fn();
  const { rerender } = render(<MasterVoiceSettings campaignId="c1" room={off} onRoom={onRoom} profiles={[]} />);
  const section = within(screen.getByRole("region", { name: "Озвучка мастера" }));
  expect(section.getAllByRole("button")).toHaveLength(1);
  fireEvent.click(section.getByRole("button", { name: "Включить" }));
  await waitFor(() => expect(onRoom).toHaveBeenCalledWith(on));
  expect(api).toHaveBeenNthCalledWith(1, "/api/campaigns/c1", { method: "PATCH", body: { tts_enabled: true } });

  rerender(<MasterVoiceSettings campaignId="c1" room={on} onRoom={onRoom} profiles={[]} />);
  expect(section.getAllByLabelText("Источник озвучки")).toHaveLength(1);
  expect(section.getAllByLabelText("Голос мастера")).toHaveLength(1);
  fireEvent.click(section.getByRole("button", { name: "Выключить" }));
  await waitFor(() => expect(onRoom).toHaveBeenCalledWith(off));
  expect(api).toHaveBeenNthCalledWith(2, "/api/campaigns/c1", { method: "PATCH", body: { tts_enabled: false } });
});
