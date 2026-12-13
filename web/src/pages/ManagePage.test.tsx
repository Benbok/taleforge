import { cleanup, screen } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { mockApi, renderWithClient } from "../author/testkit";
import ManagePage from "./ManagePage";

vi.mock("../components/Header", () => ({ default: () => null }));
vi.mock("../cabinet/PlayersTab", () => ({ default: () => <p>Состав партии</p> }));

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it.each(["/c/c1/manage", "/c/c1/manage?tab=plot"])("opens players by default at %s without plot generator tab", async (url) => {
  mockApi(({ url: path }) => path === "/api/campaigns/c1" ? {
    body: { id: "c1", name: "Склеп Давоса", is_owner: true, seats: [], scenario: { status: "lobby" } },
  } : undefined);
  renderWithClient(<Routes><Route path="/c/:id/manage" element={<ManagePage />} /></Routes>, undefined, url);

  expect(await screen.findByText("Состав партии")).toBeTruthy();
  expect(screen.getByRole("tab", { name: "Отряд и игроки" }).getAttribute("aria-selected")).toBe("true");
  expect(screen.queryByRole("tab", { name: "Сюжетная арка" })).toBeNull();
  expect(screen.queryByText(/Генератор и статус сюжета/i)).toBeNull();
});

it("opens JSON v2 table settings with the cover editor and without the questionnaire", async () => {
  mockApi(({ url }) => {
    if (url === "/api/campaigns/c1") {
      return { body: {
        id: "c1", name: "Склеп Давоса", status: "lobby", is_owner: true, seats: [], settings: {},
        scenario: { schema_version: 2, status: "lobby", collect_duration_sec: 60 },
      } };
    }
    if (url === "/api/campaigns/c1/cover") {
      return { body: { status: "idle", enabled: true, can_generate: true, image_url: null } };
    }
    return undefined;
  });
  renderWithClient(<Routes><Route path="/c/:id/manage" element={<ManagePage />} /></Routes>, undefined, "/c/c1/manage?tab=settings");

  expect((await screen.findByRole("tab", { name: "Настройки стола" })).getAttribute("aria-selected")).toBe("true");
  expect(await screen.findByRole("region", { name: "Обложка кампании" })).toBeTruthy();
  expect(screen.getByRole("spinbutton", { name: /Окно сбора реплик/ })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Анкета приключения и ожидания игроков" })).toBeNull();
});
