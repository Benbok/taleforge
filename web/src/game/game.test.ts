import { describe, expect, it, vi } from "vitest";
import { sideEffects } from "../lib/useGameSocket";
import type { Envelope } from "../lib/types";
import { useToasts } from "../stores/toasts";

// в тестах форма события упрощена: проверяем реакцию стора, а не контракт
const env = (type: string, payload: object = {}): Envelope => ({ type, campaign_id: "c1", seq: null, payload }) as unknown as Envelope;

describe("игровой экран", () => {
  it("ошибка сервера показывается причиной", () => {
    const send = vi.fn(() => true);
    sideEffects(env("error", { code: "forbidden", message: "инструменты мастера доступны только месту мастера" }), { send });
    expect(useToasts.getState().items.at(-1)?.text).toBe("инструменты мастера доступны только месту мастера");
    expect(send).not.toHaveBeenCalled();
  });
});

describe("герой", () => {
  it("лист обновляется событием сервера и сбрасывает старые разборы", async () => {
    const { useGame } = await import("../stores/game");
    const g = useGame.getState;
    g().reset();
    g().setSheet({ id: "ch1", name: "Бран", class_name: "Воин", resources: { hp: 12 } } as never);
    g().apply(env("stat.explained", { stat: "ac", character_id: "ch1", value: 16, parts: [] }));
    expect(g().explained.ac.value).toBe(16);
    g().apply(env("character.sheet", { character: { id: "ch1", name: "Бран", resources: { hp: 5 } } }));
    expect(g().sheet?.resources.hp).toBe(5);
    expect(g().sheet?.class_name).toBe("Воин"); // имя класса из REST сохраняется
    expect(g().explained).toEqual({});
  });

  it("свой герой — живой на месте игрока", async () => {
    const { myHero } = await import("./hero");
    const h = (id: string, seat: string, dead = false) =>
      ({ id, name: id, seat_id: seat, status: "active", level: 1, hp: 1, hp_max: 1, dead }) as never;
    expect(myHero({ a: h("a", "s1", true), b: h("b", "s1") }, "s1")?.id).toBe("b");
    expect(myHero({ a: h("a", "s2") }, "s1")).toBeNull();
  });
});
