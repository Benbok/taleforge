import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GraphEditConflict, GraphEditReply } from "../../lib/api.gen";
import GraphConflictPanel from "./GraphConflictPanel";
import type { ManualAnswers } from "./graphEditDecisions";

afterEach(cleanup);

function makeReply(overrides: Partial<GraphEditReply> = {}): GraphEditReply {
  return {
    request_id: "req-1",
    snapshot: "snap-1",
    status: "needs_clarification",
    node_id: "n1",
    turn: 1,
    changes: [],
    dependencies: [],
    conflicts: [],
    questions: [],
    issues: [],
    operations: [],
    option_groups: {},
    ...overrides,
  };
}

function makeMissingConflict(overrides: Partial<GraphEditConflict> = {}): GraphEditConflict {
  return {
    code: "missing_transition",
    key: "scene:n1:approach:ap_new:success",
    path: "adventure.turns[1].nodes[0].approaches[0]",
    message: "Для нового способа «ap_new» (исход success) нет исходящего перехода.",
    action: "add_transition",
    entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
    details: {},
    allowed: {
      actions: [{ node_id: "n1", approach_id: "ap_new", outcomes: ["success"] }],
      outcomes: ["success"],
      targets: [{ node_id: "n2_end_a", turn: 2, kind: "ending" }, { node_id: "n2_end_b", turn: 2, kind: "ending" }],
    },
    ...overrides,
  };
}

describe("GraphConflictPanel accessibility, collapse, narrow layout, and long text", () => {
  it("collapses and expands content while keeping heading, status, focus on toggle, and mounted answers", () => {
    const onAnswersChange = vi.fn();
    const reply = makeReply({ conflicts: [makeMissingConflict()] });
    render(
      <GraphConflictPanel
        nodeId="n1"
        turn={1}
        rawText="{}"
        nodeKind="scene"
        reply={reply}
        onApplySelectedNodeId={() => ({ ok: true })}
        answers={{ "scene:n1:approach:ap_new:success": { targetMode: "existing", targetNodeId: "n2_end_b" } }}
        onAnswersChange={onAnswersChange}
        onCheckManual={() => {}}
      />,
    );

    const panel = screen.getByRole("region", { name: "Проверка связей узла" });
    expect(screen.queryByRole("dialog")).toBeNull();

    const toggle = within(panel).getByRole("button", { name: "Свернуть панель" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const controlsId = toggle.getAttribute("aria-controls");
    expect(controlsId).toBeTruthy();
    const content = document.getElementById(controlsId!);
    expect(content).toBeTruthy();
    expect(content?.hidden).toBe(false);

    const targetSelect = within(panel).getByLabelText("Цель") as HTMLSelectElement;
    expect(targetSelect.value).toBe("n2_end_b");

    // Keyboard / click collapse keeps focus on toggle, heading & status visible, and content mounted
    toggle.focus();
    expect(document.activeElement).toBe(toggle);
    fireEvent.click(toggle);

    expect(toggle.textContent).toBe("Развернуть панель");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(toggle);
    expect(within(panel).getByRole("heading", { name: "Проверка связей" })).toBeTruthy();
    expect(within(panel).getByRole("status").textContent).toContain("Нужны уточнения");
    expect(content?.hidden).toBe(true);
    expect(content?.isConnected).toBe(true);
    expect((within(panel).getByRole("combobox", { name: "Цель", hidden: true }) as HTMLSelectElement).value).toBe("n2_end_b");

    fireEvent.click(toggle);
    expect(toggle.textContent).toBe("Свернуть панель");
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(content?.hidden).toBe(false);
    expect(document.activeElement).toBe(toggle);
    expect((within(panel).getByLabelText("Цель") as HTMLSelectElement).value).toBe("n2_end_b");
  });

  it("announces blocking reason and checking state via role=status and disabled button title", () => {
    const unsupported = makeMissingConflict({
      code: "ambiguous_duplicate",
      key: "scene:n1:dup",
      message: "Неоднозначный дубль.",
      action: "fix_duplicates",
    });
    const reply = makeReply({ conflicts: [unsupported] });
    const ui = render(
      <GraphConflictPanel
        nodeId="n1"
        turn={1}
        rawText="{}"
        nodeKind="scene"
        reply={reply}
        onApplySelectedNodeId={() => ({ ok: true })}
        answers={{}}
        onAnswersChange={() => {}}
        onCheckManual={() => {}}
      />,
    );

    const panel = screen.getByRole("region", { name: "Проверка связей узла" });
    const status = within(panel).getByRole("status");
    const button = within(panel).getByRole("button", { name: "Проверить и показать изменения" });
    expect(button).toHaveProperty("disabled", true);
    expect(status.textContent).toContain("Ручная проверка недоступна:");
    expect(status.textContent).toContain("Документ целиком");
    expect(button.getAttribute("title")).toContain("Документ целиком");

    ui.rerender(
      <GraphConflictPanel
        nodeId="n1"
        turn={1}
        rawText="{}"
        nodeKind="scene"
        reply={makeReply({ conflicts: [makeMissingConflict()] })}
        onApplySelectedNodeId={() => ({ ok: true })}
        answers={{}}
        onAnswersChange={() => {}}
        onCheckManual={() => {}}
        checking
      />,
    );
    const checkingButton = within(panel).getByRole("button", { name: "Проверить и показать изменения" });
    expect(checkingButton).toHaveProperty("disabled", true);
    expect(within(panel).getByRole("status").textContent).toContain("Проверяем изменения…");
    expect(checkingButton.getAttribute("title")).toContain("Проверка решений уже идёт");
  });

  it("renders very long IDs, keys, paths, and messages intact with wrapping and reachable controls", () => {
    const longId = `scene_${"very_long_segment_".repeat(12)}end`;
    const longKey = `scene:${longId}:approach:${"long_approach_".repeat(10)}:success`;
    const longPath = `adventure.turns[1].nodes[0].approaches[0].${"nested_field.".repeat(10)}description`;
    const longMessage = `Очень длинное сообщение об ошибке ${"без_пробелов_".repeat(15)}конец`;
    const reply = makeReply({
      conflicts: [
        makeMissingConflict({
          key: longKey,
          path: longPath,
          message: longMessage,
          allowed: {
            actions: [{ node_id: longId, approach_id: "ap_new", outcomes: ["success"] }],
            outcomes: ["success"],
            targets: [{ node_id: `target_${"x".repeat(80)}`, turn: 2, kind: "ending" }],
          },
        }),
      ],
    });
    render(
      <GraphConflictPanel
        nodeId={longId}
        turn={1}
        rawText="{}"
        nodeKind="scene"
        reply={reply}
        onApplySelectedNodeId={() => ({ ok: true })}
        answers={{}}
        onAnswersChange={() => {}}
        onCheckManual={() => {}}
      />,
    );

    const panel = screen.getByRole("region", { name: "Проверка связей узла" });
    expect(panel.className).toContain("min-w-0");
    expect(panel.textContent).toContain(longId);
    expect(panel.textContent).toContain(longKey);
    expect(panel.textContent).toContain(longPath);
    expect(panel.textContent).toContain(longMessage);
    const button = within(panel).getByRole("button", { name: "Проверить и показать изменения" });
    expect(button).toBeTruthy();
    expect(button).toHaveProperty("disabled", false);
  });

  it("drops clue effect consent when the approach, outcome, snapshot, or text changes, supports valid reconsent, and preserves unrelated answers", () => {
    const clueConflict: GraphEditConflict = {
      code: "clue_source_missing_action",
      key: "clue:clue_1:source:n1:ap_old",
      path: "adventure.clues[0]",
      message: "Источник улики ссылается на отсутствующий способ.",
      action: "manual_review",
      entity: { clue_id: "clue_1", node_id: "n1", approach_id: "ap_old" },
      details: {},
      allowed: {
        actions: [
          { node_id: "n1", approach_id: "ap_new", outcomes: ["success", "failure"] },
          { node_id: "n1", approach_id: "ap_alt", outcomes: ["success", "failure"] },
        ],
        outcomes: ["success", "failure"],
        targets: [],
      },
    };
    const otherConflict = makeMissingConflict({
      key: "scene:n1:approach:ap_other:success",
      entity: { node_id: "n1", approach_id: "ap_other", outcome: "success" },
    });
    const reply = makeReply({ conflicts: [clueConflict, otherConflict] });
    const changes: ManualAnswers[] = [];
    function Harness({ activeReply, text }: { activeReply: GraphEditReply; text: string }) {
      const [answers, setAnswers] = useState<ManualAnswers>({
        [otherConflict.key]: { transitionId: "t_keep_unrelated", targetMode: "existing", targetNodeId: "n2_end_b" },
      });
      return (
        <GraphConflictPanel
          nodeId="n1"
          turn={1}
          rawText={text}
          nodeKind="scene"
          reply={activeReply}
          onApplySelectedNodeId={() => ({ ok: true })}
          answers={answers}
          onAnswersChange={(next) => {
            changes.push(next);
            setAnswers(next);
          }}
          onCheckManual={() => {}}
        />
      );
    }
    const view = render(<Harness activeReply={reply} text='{"id":"n1","v":1}' />);

    const clueItem = screen.getByText(/Источник улики ссылается/).closest("li")!;
    const checkbox = within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ });
    expect(checkbox.closest("label")?.textContent ?? "").toContain("ap_new");
    expect(checkbox.closest("label")?.textContent ?? "").toContain("success");
    expect(checkbox).toHaveProperty("checked", false);

    // 1. Toggle consent ON -> switch approach (target action) -> consent clears
    fireEvent.click(checkbox);
    expect(checkbox).toHaveProperty("checked", true);
    expect(changes.at(-1)?.[clueConflict.key]).toMatchObject({
      approachId: "ap_new",
      outcome: "success",
      allowAddEffect: true,
      allowAddEffectApproachId: "ap_new",
      allowAddEffectOutcome: "success",
      allowAddEffectSnapshot: "snap-1",
      allowAddEffectText: '{"id":"n1","v":1}',
    });

    fireEvent.change(within(clueItem).getByLabelText("Способ"), { target: { value: "ap_alt" } });
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", false);
    const afterApproach = changes.at(-1)?.[clueConflict.key];
    expect(afterApproach).toMatchObject({ approachId: "ap_alt", allowAddEffect: false });
    expect(afterApproach?.allowAddEffectApproachId).toBeUndefined();
    expect(afterApproach?.allowAddEffectOutcome).toBeUndefined();
    expect(afterApproach?.allowAddEffectSnapshot).toBeUndefined();
    expect(afterApproach?.allowAddEffectText).toBeUndefined();

    // 2. Valid explicit reconsent for ap_alt + success -> then switch outcome -> consent clears
    fireEvent.click(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }));
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", true);
    fireEvent.change(within(clueItem).getByLabelText("Исход"), { target: { value: "failure" } });
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", false);
    const afterOutcome = changes.at(-1)?.[clueConflict.key];
    expect(afterOutcome).toMatchObject({ approachId: "ap_alt", outcome: "failure", allowAddEffect: false });
    expect(afterOutcome?.allowAddEffectOutcome).toBeUndefined();
    expect(afterOutcome?.allowAddEffectSnapshot).toBeUndefined();
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект/ }).closest("label")?.textContent)
      .toContain("failure");

    // 3. Valid explicit reconsent for ap_alt + failure -> then uncheck clears binding metadata
    fireEvent.click(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }));
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", true);
    fireEvent.click(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }));
    expect(changes.at(-1)?.[clueConflict.key]?.allowAddEffect).toBe(false);
    expect(changes.at(-1)?.[clueConflict.key]?.allowAddEffectApproachId).toBeUndefined();

    // 4. Reconsent again, then change text and snapshot: saved consent stops applying while unrelated answer stays
    fireEvent.click(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }));
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", true);

    view.rerender(<Harness activeReply={reply} text='{"id":"n1","v":2}' />);
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", false);
    expect((screen.getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_keep_unrelated");

    view.rerender(<Harness activeReply={makeReply({ snapshot: "snap-2", conflicts: [clueConflict, otherConflict] })} text='{"id":"n1","v":1}' />);
    expect(within(clueItem).getByRole("checkbox", { name: /Разрешить добавить эффект раскрытия улики/ }))
      .toHaveProperty("checked", false);
    expect((screen.getByLabelText("ID перехода") as HTMLInputElement).value).toBe("t_keep_unrelated");
  });

  it("blocks submission and shows a clear reason when two transitions rebind into the same outgoing slot", () => {
    const rebindA: GraphEditConflict = {
      code: "transition_missing_action",
      key: "scene:n1:transition:t_a:ap_old_a",
      path: "adventure.transitions[0]",
      message: "Переход t_a потерял способ.",
      action: "rebind_transition",
      entity: { node_id: "n1", transition_id: "t_a", approach_id: "ap_old_a", outcome: "success", to_node_id: "n2_end_a" },
      details: {},
      allowed: { outcomes: ["success"] },
      option_group: "og:1",
    };
    const rebindB: GraphEditConflict = {
      code: "transition_missing_action",
      key: "scene:n1:transition:t_b:ap_old_b",
      path: "adventure.transitions[1]",
      message: "Переход t_b потерял способ.",
      action: "rebind_transition",
      entity: { node_id: "n1", transition_id: "t_b", approach_id: "ap_old_b", outcome: "success", to_node_id: "n2_end_b" },
      details: {},
      allowed: { outcomes: ["success"] },
      option_group: "og:1",
    };
    const missingCovered = makeMissingConflict({
      allowed: { outcomes: ["success"] },
      option_group: "og:1",
    });
    const reply = makeReply({
      conflicts: [rebindA, rebindB, missingCovered],
      dependencies: [
        {
          key: "transition:t_a",
          kind: "outgoing_transition",
          status: "changed",
          details: { transition_id: "t_a", from_node_id: "n1", to_node_id: "n2_end_a", trigger: { kind: "approach", approach_id: "ap_old_a", outcome: "success" } },
        },
        {
          key: "transition:t_b",
          kind: "outgoing_transition",
          status: "changed",
          details: { transition_id: "t_b", from_node_id: "n1", to_node_id: "n2_end_b", trigger: { kind: "approach", approach_id: "ap_old_b", outcome: "success" } },
        },
      ],
      option_groups: {
        "og:1": {
          actions: [{ node_id: "n1", approach_id: "ap_new", outcomes: ["success"] }],
          targets: [{ node_id: "n2_end_a", turn: 2, kind: "ending" }, { node_id: "n2_end_b", turn: 2, kind: "ending" }],
        },
      },
    });
    render(
      <GraphConflictPanel
        nodeId="n1"
        turn={1}
        rawText="{}"
        nodeKind="scene"
        reply={reply}
        onApplySelectedNodeId={() => ({ ok: true })}
        answers={{
          [rebindA.key]: { mode: "rebind", approachId: "ap_new", outcome: "success", targetMode: "existing", targetNodeId: "n2_end_a" },
          [rebindB.key]: { mode: "rebind", approachId: "ap_new", outcome: "success", targetMode: "existing", targetNodeId: "n2_end_b" },
        }}
        onAnswersChange={() => {}}
        onCheckManual={() => {}}
      />,
    );
    const panel = screen.getByRole("region", { name: "Проверка связей узла" });
    const submit = within(panel).getByRole("button", { name: "Проверить и показать изменения" });
    expect(submit).toHaveProperty("disabled", true);
    expect(within(panel).getAllByRole("status")[0].textContent).toMatch(/один выход|несколько переходов/i);
    expect(panel.textContent).not.toContain("Этот отсутствующий выход закроет перепривязка");
  });
});
