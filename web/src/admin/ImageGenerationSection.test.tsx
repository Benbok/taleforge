import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import ImageGenerationSection from "./ImageGenerationSection";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("проверяет выбранный вариант до сохранения и показывает миниатюру", async () => {
  const calls = vi.fn(async (url: string) =>
    url.endsWith("/check")
      ? Response.json({
          provider: "gemini",
          model: "gemini-test",
          latency_ms: 1250,
          preview: "data:image/webp;base64,dGVzdA==",
        })
      : Response.json({
          provider: null,
          server_provider: "comfyui",
          gemini_configured: true,
          gemini_model: "gemini-test",
        }),
  );
  vi.stubGlobal("fetch", calls);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ImageGenerationSection superAdmin />
    </QueryClientProvider>,
  );

  fireEvent.click(await screen.findByRole("radio", { name: /облачная генерация/i }));
  fireEvent.click(screen.getByRole("button", { name: "Проверить модель" }));
  expect(await screen.findByRole("img", { name: "Тестовое изображение" })).toBeTruthy();
  expect(screen.getByText("1,25 с")).toBeTruthy();
  expect(calls).toHaveBeenCalledTimes(2);
  expect(calls).toHaveBeenCalledWith(
    "/api/admin/image-generation/check",
    expect.objectContaining({ method: "POST", body: JSON.stringify({ provider: "gemini" }) }),
  );
});
