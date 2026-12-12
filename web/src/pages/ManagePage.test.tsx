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
