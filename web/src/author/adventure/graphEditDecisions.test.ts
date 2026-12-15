import { describe, expect, it } from "vitest";
import type { GraphEditConflict, GraphEditDependency, GraphEditReply } from "../../lib/api.gen";
import {
  allowedManualActions,
  allowedManualTargets,
  buildManualDecision,
  coveredMissingTransitions,
  defaultManualAnswer,
  defaultManualAnswers,
  evaluateManualDecisions,
  manualConflictKind,
  type ManualAnswer,
  type ManualAnswers,
} from "./graphEditDecisions";

function conflict(code: string, overrides: Partial<GraphEditConflict> = {}): GraphEditConflict {
  return {
    code,
    key: `key:${code}`,
    message: `Conflict ${code}`,
    action: "manual_review",
    entity: {},
    details: {},
    allowed: { actions: [], outcomes: [], targets: [] },
    ...overrides,
  };
}

function action(node_id: string, approach_id: string, outcomes = ["success", "failure"]) {
  return { node_id, approach_id, outcomes, has_check: true, difficulty: 11 };
}

function target(node_id: string, kind = "ending") {
  return { node_id, turn: 2, kind };
}

function outgoingDependency(
  transition_id: string,
  overrides: Record<string, unknown> = {},
): GraphEditDependency {
  return {
    key: `transition:${transition_id}`,
    kind: "outgoing_transition",
    status: "changed",
    node_id: "n1",
    approach_id: "ap_old",
    details: {
      transition_id,
      from_node_id: "n1",
      to_node_id: "n2_end_a",
      trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
      ...overrides,
    },
  };
}

describe("graphEditDecisions", () => {
  it("classifies supported conflict codes and flags unsupported ones", () => {
    expect(manualConflictKind(conflict("missing_transition"))).toBe("add_transition");
    for (const code of ["transition_missing_action", "transition_outcome_invalid", "transition_trigger_invalid"]) {
      expect(manualConflictKind(conflict(code))).toBe("rebind_transition");
    }
    for (const code of ["clue_source_missing_action", "clue_source_not_revealed", "clue_effect_outcome_changed"]) {
      expect(manualConflictKind(conflict(code))).toBe("rebind_clue_source");
    }
    expect(manualConflictKind(conflict("route_step_missing_action"))).toBe("rebind_route_step");
    expect(manualConflictKind(conflict("node_id_mismatch"))).toBe("unsupported");
    expect(manualConflictKind(conflict("ambiguous_duplicate"))).toBe("unsupported");
  });

  it("builds a typed add_transition decision for the first allowed target and sane defaults", () => {
    const item = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: {
        actions: [action("n1", "ap_new", ["success"])],
        outcomes: ["success"],
        targets: [target("n2_end_a"), target("n2_end_b")],
      },
    });
    const defaults = defaultManualAnswer(item);
    expect(defaults).toMatchObject({
      transitionId: "t_ap_new_success",
      targetMode: "existing",
      targetNodeId: "n2_end_a",
    });
    expect(buildManualDecision(item, defaults, [])).toEqual({
      kind: "add_transition",
      conflict_key: item.key,
      transition_id: "t_ap_new_success",
      target: { kind: "existing", node_id: "n2_end_a" },
    });
  });

  it("uses defaults when fields are omitted and sanitizes special approach ids", () => {
    const item = conflict("missing_transition", {
      key: "scene:n1:approach:$improvised:failure",
      entity: { node_id: "n1", approach_id: "$improvised", outcome: "failure" },
      allowed: {
        actions: [action("n1", "ap_new", ["success", "failure"]), action("n1", "$improvised", ["failure"])],
        outcomes: ["failure"],
        targets: [target("n2_end_b")],
      },
    });
    const decision = buildManualDecision(item, {}, []);
    expect(decision).toEqual({
      kind: "add_transition",
      conflict_key: item.key,
      transition_id: "t_improvised_failure",
      target: { kind: "existing", node_id: "n2_end_b" },
    });
  });

  it("creates a new ending target and rejects blank ending fields or invalid ids", () => {
    const item = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: { actions: [], outcomes: ["success"], targets: [] },
    });
    const filled: ManualAnswer = {
      targetMode: "new_ending",
      newEndingId: "ending_refuse",
      newEndingTitle: "Отказ",
      newEndingDescription: "Корвус убирает договор.",
      newEndingBranchId: "br_a",
    };
    expect(buildManualDecision(item, filled, [])).toEqual({
      kind: "add_transition",
      conflict_key: item.key,
      transition_id: "t_ap_new_success",
      target: {
        kind: "new_ending",
        node_id: "ending_refuse",
        title: "Отказ",
        description: "Корвус убирает договор.",
        branch_id: "br_a",
      },
    });
    expect(defaultManualAnswer(item)).toMatchObject({ targetMode: "new_ending" });
    expect(buildManualDecision(item, { ...filled, newEndingId: "  " }, [])).toMatch(/Идентификатор нового финала/);
    expect(buildManualDecision(item, { ...filled, newEndingId: "Bad Id" }, [])).toMatch(/Идентификатор нового финала/);
    expect(buildManualDecision(item, { ...filled, newEndingTitle: " " }, [])).toMatch(/название/i);
    expect(buildManualDecision(item, { ...filled, newEndingDescription: "" }, [])).toMatch(/описание/i);
    expect(buildManualDecision(item, { ...filled, newEndingBranchId: "Bad Branch" }, [])).toMatch(/ветк/i);
  });

  it("validates add_transition transition id and existing target against allowed targets", () => {
    const item = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: {
        actions: [action("n1", "ap_new")],
        outcomes: ["success"],
        targets: [target("n2_end_a")],
      },
    });
    expect(buildManualDecision(item, { transitionId: "" }, [])).toMatch(/Идентификатор перехода/);
    expect(buildManualDecision(item, { transitionId: "Bad Id" }, [])).toMatch(/Идентификатор перехода/);
    expect(buildManualDecision(item, { targetNodeId: "n2_end_b" }, [])).toMatch(/допустимых цел/i);
    expect(buildManualDecision(item, { targetMode: "existing", targetNodeId: "" }, [])).toMatch(/цел/i);
  });

  it("rebinds a transition using expected values from the matching outgoing dependency", () => {
    const item = conflict("transition_missing_action", {
      key: "scene:n1:transition:t_missing:ap_old",
      entity: { node_id: "n1", transition_id: "t_missing", approach_id: "ap_old", outcome: "success", to_node_id: "n2_end_a" },
      allowed: {
        actions: [action("n1", "ap_new"), action("n1", "$improvised", ["failure"])],
        outcomes: ["success", "failure"],
        targets: [target("n2_end_a"), target("n2_end_b")],
      },
    });
    const dependencies = [
      outgoingDependency("t_other", {
        from_node_id: "n_other",
        to_node_id: "n3",
        trigger: { kind: "approach", approach_id: "ap_other", outcome: "failure" },
      }),
      outgoingDependency("t_missing"),
    ];
    const defaults = defaultManualAnswer(item);
    expect(defaults).toMatchObject({
      mode: "rebind",
      approachId: "ap_new",
      outcome: "success",
      targetMode: "existing",
      targetNodeId: "n2_end_a",
    });
    expect(buildManualDecision(item, defaults, dependencies)).toEqual({
      kind: "rebind_transition",
      conflict_key: item.key,
      expected: {
        from_node_id: "n1",
        to_node_id: "n2_end_a",
        trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
      },
      approach_id: "ap_new",
      outcome: "success",
      target: { kind: "existing", node_id: "n2_end_a" },
    });
    expect(
      buildManualDecision(item, { ...defaults, approachId: "ap_unknown" }, dependencies),
    ).toMatch(/допустимых действи/i);
    expect(
      buildManualDecision(item, { ...defaults, outcome: "critical" }, dependencies),
    ).toMatch(/исход/i);
    expect(
      buildManualDecision(item, { ...defaults, targetNodeId: "n2_missing" }, dependencies),
    ).toMatch(/допустимых цел/i);
  });

  it("supports remove_transition with the expected transition and rejects missing dependency", () => {
    const item = conflict("transition_outcome_invalid", {
      key: "scene:n1:transition:t_bad:ap_old:success",
      entity: { node_id: "n1", transition_id: "t_bad", approach_id: "ap_old", outcome: "success", to_node_id: "n2_end_a" },
      allowed: { actions: [action("n1", "ap_old", ["failure"])], outcomes: ["failure"], targets: [target("n2_end_a")] },
    });
    const dependencies = [outgoingDependency("t_bad")];
    expect(buildManualDecision(item, { mode: "remove" }, dependencies)).toEqual({
      kind: "remove_transition",
      conflict_key: item.key,
      expected: {
        from_node_id: "n1",
        to_node_id: "n2_end_a",
        trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
      },
    });
    expect(buildManualDecision(item, { mode: "rebind" }, [])).toMatch(/не найден исходный переход/i);
    expect(
      buildManualDecision(item, { mode: "remove" }, [
        outgoingDependency("t_bad", { trigger: { kind: "weird" } }),
      ]),
    ).toMatch(/триггер/i);
    expect(defaultManualAnswer(item).outcome).toBe("failure");
  });

  it("rebinds a clue source with expected reference, outcome and allow_add_effect default false", () => {
    const item = conflict("clue_source_missing_action", {
      key: "clue:clue_1:source:n1:ap_old",
      entity: { clue_id: "clue_1", node_id: "n1", approach_id: "ap_old" },
      allowed: {
        actions: [action("n1", "ap_new", ["success", "failure"]), action("n1", "ap_old", ["failure"])],
        outcomes: ["success", "failure"],
        targets: [],
      },
    });
    const defaults = defaultManualAnswer(item);
    expect(defaults).toMatchObject({ approachId: "ap_new", outcome: "success", allowAddEffect: false });
    expect(buildManualDecision(item, defaults, [])).toEqual({
      kind: "rebind_clue_source",
      conflict_key: item.key,
      expected: { node_id: "n1", approach_id: "ap_old" },
      approach_id: "ap_new",
      outcome: "success",
      allow_add_effect: false,
    });
    expect(
      buildManualDecision(
        item,
        {
          ...defaults,
          outcome: "failure",
          allowAddEffect: true,
          allowAddEffectApproachId: "ap_new",
          allowAddEffectOutcome: "failure",
          allowAddEffectSnapshot: "snap-1",
        },
        [],
        undefined,
        "snap-1",
      ),
    ).toMatchObject({ allow_add_effect: true, outcome: "failure" });
    // Согласие не переносится на другую пару способ+исход или другой снимок.
    const consent = {
      ...defaults,
      outcome: "failure",
      allowAddEffect: true,
      allowAddEffectApproachId: "ap_new",
      allowAddEffectOutcome: "failure",
      allowAddEffectSnapshot: "snap-1",
    };
    expect(buildManualDecision(item, consent, [], undefined, "snap-2")).toMatchObject({ allow_add_effect: false });
    expect(
      buildManualDecision(item, { ...consent, allowAddEffectApproachId: "ap_old" }, [], undefined, "snap-1"),
    ).toMatchObject({ allow_add_effect: false });
    expect(
      buildManualDecision(item, { ...consent, allowAddEffectOutcome: "success" }, [], undefined, "snap-1"),
    ).toMatchObject({ allow_add_effect: false });
    expect(
      buildManualDecision(item, { ...defaults, outcome: "failure", allowAddEffect: true }, [], undefined, "snap-1"),
    ).toMatchObject({ allow_add_effect: false });
    // Небулево / приведённое значение и смена rawText не дают согласия.
    expect(
      buildManualDecision(
        item,
        {
          ...consent,
          allowAddEffect: "true" as unknown as boolean,
        },
        [],
        undefined,
        "snap-1",
      ),
    ).toMatchObject({ allow_add_effect: false });
    expect(
      buildManualDecision(
        item,
        { ...consent, allowAddEffectText: '{"v":1}' },
        [],
        undefined,
        "snap-1",
        '{"v":2}',
      ),
    ).toMatchObject({ allow_add_effect: false });
    expect(
      buildManualDecision(
        item,
        { ...consent, allowAddEffectText: '{"v":1}' },
        [],
        undefined,
        "snap-1",
        '{"v":1}',
      ),
    ).toMatchObject({ allow_add_effect: true });
    expect(buildManualDecision(item, { ...defaults, approachId: "ap_bad" }, [])).toMatch(/допустимых действи/i);
    expect(buildManualDecision(item, { ...defaults, outcome: "critical" }, [])).toMatch(/исход/i);
    expect(buildManualDecision(item, { ...defaults, outcome: "" }, [])).toMatch(/исход/i);
  });

  it("rebinds a route step with expected reference from the conflict entity", () => {
    const item = conflict("route_step_missing_action", {
      key: "task:t_1:route:r_1:step:n1:ap_old",
      entity: { task_id: "t_1", route_id: "r_1", node_id: "n1", approach_id: "ap_old" },
      allowed: { actions: [action("n1", "ap_new"), action("n2", "ap_other")], outcomes: ["success"], targets: [] },
    });
    const defaults = defaultManualAnswer(item);
    expect(defaults).toMatchObject({ approachId: "ap_new" });
    expect(buildManualDecision(item, defaults, [])).toEqual({
      kind: "rebind_route_step",
      conflict_key: item.key,
      expected: { node_id: "n1", approach_id: "ap_old" },
      approach_id: "ap_new",
    });
    expect(buildManualDecision(item, { approachId: "ap_bad" }, [])).toMatch(/допустимых действи/i);
    expect(
      buildManualDecision(item, defaults, []),
    ).not.toHaveProperty("outcome");
  });

  it("aggregates missing and unsupported conflicts as Russian issues for disabling the button", () => {
    const supported = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: { actions: [action("n1", "ap_new")], outcomes: ["success"], targets: [target("n2_end_a")] },
    });
    const unsupported = conflict("node_id_mismatch", { key: "node:n1:id" });
    expect(defaultManualAnswers([supported, unsupported])).toEqual({
      [supported.key]: defaultManualAnswer(supported),
    });
    const missing = evaluateManualDecisions([supported], {}, []);
    expect(missing.decisions).toEqual([]);
    expect(missing.issues).toHaveLength(1);
    expect(missing.issues[0].conflictKey).toBe(supported.key);
    expect(missing.issues[0].message).toMatch(/не выбрано решение/i);

    const unsupportedResult = evaluateManualDecisions([supported, unsupported], defaultManualAnswers([supported, unsupported]), []);
    expect(unsupportedResult.decisions).toHaveLength(1);
    expect(unsupportedResult.issues).toHaveLength(1);
    expect(unsupportedResult.issues[0].conflictKey).toBe(unsupported.key);
    expect(unsupportedResult.issues[0].message).toMatch(/Документ целиком/);

    const ok = evaluateManualDecisions([supported], defaultManualAnswers([supported]), []);
    expect(ok.issues).toEqual([]);
    expect(ok.decisions).toHaveLength(1);
  });

  it("does not add a second transition when a rebind already closes the same missing exit", () => {
    const missing = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: { actions: [action("n1", "ap_new")], outcomes: ["success"], targets: [target("n2_end_a")] },
    });
    const rebind = conflict("transition_missing_action", {
      key: "scene:n1:transition:t_missing:ap_old",
      entity: { node_id: "n1", transition_id: "t_missing", approach_id: "ap_old", outcome: "success", to_node_id: "n2_end_a" },
      allowed: {
        actions: [action("n1", "ap_new")],
        outcomes: ["success"],
        targets: [target("n2_end_a")],
      },
    });
    const dependencies = [outgoingDependency("t_missing")];
    const answers: ManualAnswers = {
      [missing.key]: defaultManualAnswer(missing),
      [rebind.key]: defaultManualAnswer(rebind),
    };
    const result = evaluateManualDecisions([missing, rebind], answers, dependencies);
    expect(result.issues).toEqual([]);
    expect(result.decisions).toEqual([
      expect.objectContaining({
        kind: "rebind_transition",
        conflict_key: rebind.key,
        approach_id: "ap_new",
        outcome: "success",
      }),
    ]);
    expect(coveredMissingTransitions([missing, rebind], answers, dependencies)).toEqual({
      [missing.key]: "t_missing",
    });

    // Скрытая форма пропускается даже без ответа или с прежним невалидным ответом.
    for (const missingAnswer of [undefined, { targetNodeId: "" }]) {
      const rebindOnly = { [rebind.key]: answers[rebind.key] };
      const input = missingAnswer === undefined ? rebindOnly : { ...rebindOnly, [missing.key]: missingAnswer };
      expect(evaluateManualDecisions([missing, rebind], input, dependencies)).toEqual(result);
    }

    // Перепривязка на другой исход не закрывает этот отсутствующий выход.
    const otherOutcome = conflict("transition_missing_action", {
      ...rebind,
      allowed: {
        actions: [action("n1", "ap_new", ["failure"])],
        outcomes: ["failure"],
        targets: [target("n2_end_a")],
      },
    });
    const otherAnswers: ManualAnswers = {
      [missing.key]: defaultManualAnswer(missing),
      [otherOutcome.key]: defaultManualAnswer(otherOutcome),
    };
    const other = evaluateManualDecisions([missing, otherOutcome], otherAnswers, dependencies);
    expect(other.decisions.map((decision) => decision.kind).sort()).toEqual([
      "add_transition",
      "rebind_transition",
    ]);
    expect(coveredMissingTransitions([missing, otherOutcome], otherAnswers, dependencies)).toEqual({});
  });

  it("expands compact server conflicts from option_groups while keeping conflict outcomes", () => {
    const optionGroups: GraphEditReply["option_groups"] = {
      "og:test": {
        actions: [action("n1", "ap_new", ["success", "failure"]), action("n1", "ap_alt", ["success"])],
        targets: [target("n2_end_a"), target("n2_end_b")],
      },
    };

    const addItem = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: { outcomes: ["success"] },
      option_group: "og:test",
    });
    expect(allowedManualActions(addItem, optionGroups).map((item) => item.approachId)).toEqual([
      "ap_new",
      "ap_alt",
    ]);
    expect(allowedManualTargets(addItem, optionGroups).map((item) => item.nodeId)).toEqual([
      "n2_end_a",
      "n2_end_b",
    ]);
    expect(defaultManualAnswer(addItem, optionGroups)).toMatchObject({
      transitionId: "t_ap_new_success",
      targetMode: "existing",
      targetNodeId: "n2_end_a",
    });
    expect(defaultManualAnswers([addItem], optionGroups)).toEqual({
      [addItem.key]: defaultManualAnswer(addItem, optionGroups),
    });
    expect(buildManualDecision(addItem, undefined, [], optionGroups)).toEqual({
      kind: "add_transition",
      conflict_key: addItem.key,
      transition_id: "t_ap_new_success",
      target: { kind: "existing", node_id: "n2_end_a" },
    });

    const rebindTransition = conflict("transition_missing_action", {
      key: "scene:n1:transition:t_missing:ap_old",
      entity: {
        node_id: "n1",
        transition_id: "t_missing",
        approach_id: "ap_old",
        outcome: "success",
        to_node_id: "n2_end_b",
      },
      allowed: { outcomes: ["success"] },
      option_group: "og:test",
    });
    const deps = [outgoingDependency("t_missing")];
    expect(defaultManualAnswer(rebindTransition, optionGroups)).toMatchObject({
      mode: "rebind",
      approachId: "ap_new",
      outcome: "success",
      targetMode: "existing",
      targetNodeId: "n2_end_b",
    });
    expect(buildManualDecision(rebindTransition, undefined, deps, optionGroups)).toEqual({
      kind: "rebind_transition",
      conflict_key: rebindTransition.key,
      expected: {
        from_node_id: "n1",
        to_node_id: "n2_end_a",
        trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" },
      },
      approach_id: "ap_new",
      outcome: "success",
      target: { kind: "existing", node_id: "n2_end_b" },
    });
    expect(
      buildManualDecision(rebindTransition, { outcome: "failure" }, deps, optionGroups),
    ).toMatch(/исход/i);

    const rebindClue = conflict("clue_source_missing_action", {
      key: "clue:clue_1:source:n1:ap_old",
      entity: { clue_id: "clue_1", node_id: "n1", approach_id: "ap_old" },
      allowed: { outcomes: ["success", "failure"] },
      option_group: "og:test",
    });
    expect(defaultManualAnswer(rebindClue, optionGroups)).toMatchObject({
      approachId: "ap_new",
      outcome: "success",
      allowAddEffect: false,
    });
    expect(buildManualDecision(rebindClue, undefined, [], optionGroups)).toEqual({
      kind: "rebind_clue_source",
      conflict_key: rebindClue.key,
      expected: { node_id: "n1", approach_id: "ap_old" },
      approach_id: "ap_new",
      outcome: "success",
      allow_add_effect: false,
    });

    const rebindRoute = conflict("route_step_missing_action", {
      key: "task:t_1:route:r_1:step:n1:ap_old",
      entity: { task_id: "t_1", route_id: "r_1", node_id: "n1", approach_id: "ap_old" },
      allowed: { outcomes: ["success"] },
      option_group: "og:test",
    });
    expect(defaultManualAnswer(rebindRoute, optionGroups)).toMatchObject({ approachId: "ap_new" });
    expect(buildManualDecision(rebindRoute, undefined, [], optionGroups)).toEqual({
      kind: "rebind_route_step",
      conflict_key: rebindRoute.key,
      expected: { node_id: "n1", approach_id: "ap_old" },
      approach_id: "ap_new",
    });

    const evaluated = evaluateManualDecisions(
      [addItem, rebindTransition, rebindClue, rebindRoute],
      defaultManualAnswers([addItem, rebindTransition, rebindClue, rebindRoute], optionGroups),
      deps,
      optionGroups,
    );
    expect(evaluated.issues).toEqual([]);
    // Перепривязка к ap_new/success закрывает отсутствующий выход addItem:
    // отдельное добавление для него не отправляется.
    expect(evaluated.decisions).toHaveLength(3);
    expect(evaluated.decisions.map((decision) => decision.kind)).toEqual([
      "rebind_transition",
      "rebind_clue_source",
      "rebind_route_step",
    ]);
  });

  it("fails closed on duplicate rebinding into the same slot and grounds slot by scene, action outcomes, and unmatched conflicts", () => {
    const optionGroups: GraphEditReply["option_groups"] = {
      "og:scene": {
        actions: [
          action("n1", "ap_new", ["success"]),
          action("n1", "ap_other", ["failure"]),
        ],
        targets: [target("n2_end_a"), target("n2_end_b")],
      },
    };
    const rebind1 = conflict("transition_missing_action", {
      key: "scene:n1:transition:t_old_1:ap_old",
      entity: { node_id: "n1", transition_id: "t_old_1", approach_id: "ap_old", outcome: "success", to_node_id: "n2_end_a" },
      allowed: { outcomes: ["success", "failure"] },
      option_group: "og:scene",
    });
    const rebind2 = conflict("transition_outcome_invalid", {
      key: "scene:n1:transition:t_old_2:ap_old_2",
      entity: { node_id: "n1", transition_id: "t_old_2", approach_id: "ap_old_2", outcome: "success", to_node_id: "n2_end_b" },
      allowed: { outcomes: ["success", "failure"] },
      option_group: "og:scene",
    });
    const missingCovered = conflict("missing_transition", {
      key: "scene:n1:approach:ap_new:success",
      entity: { node_id: "n1", approach_id: "ap_new", outcome: "success" },
      allowed: { outcomes: ["success"] },
      option_group: "og:scene",
    });
    const missingUnmatched = conflict("missing_transition", {
      key: "scene:n1:approach:ap_other:failure",
      entity: { node_id: "n1", approach_id: "ap_other", outcome: "failure" },
      allowed: { outcomes: ["failure"] },
      option_group: "og:scene",
    });
    const missingOtherScene = conflict("missing_transition", {
      key: "scene:n_other:approach:ap_new:success",
      entity: { node_id: "n_other", approach_id: "ap_new", outcome: "success" },
      allowed: { outcomes: ["success"] },
      option_group: "og:scene",
    });
    const deps = [
      outgoingDependency("t_old_1"),
      outgoingDependency("t_old_2", { to_node_id: "n2_end_b", trigger: { kind: "approach", approach_id: "ap_old_2", outcome: "success" } }),
    ];

    // 1. Selecting an outcome not permitted for the chosen action fails closed
    expect(
      buildManualDecision(rebind1, { mode: "rebind", approachId: "ap_new", outcome: "failure", targetMode: "existing", targetNodeId: "n2_end_a" }, deps, optionGroups),
    ).toMatch(/исход/i);

    // 2. Duplicate rebinding into (n1, ap_new, success) fails closed with clear reason and no ambiguous coverage
    const dupAnswers: ManualAnswers = {
      [rebind1.key]: { mode: "rebind", approachId: "ap_new", outcome: "success", targetMode: "existing", targetNodeId: "n2_end_a" },
      [rebind2.key]: { mode: "rebind", approachId: "ap_new", outcome: "success", targetMode: "existing", targetNodeId: "n2_end_b" },
      [missingUnmatched.key]: { transitionId: "t_other_fail", targetMode: "existing", targetNodeId: "n2_end_b" },
    };
    const dupResult = evaluateManualDecisions(
      [rebind1, rebind2, missingCovered, missingUnmatched],
      dupAnswers,
      deps,
      optionGroups,
    );
    expect(dupResult.issues.length).toBeGreaterThanOrEqual(2);
    expect(dupResult.issues.map((i) => i.message).join(" ")).toMatch(/один выход|несколько переходов/i);
    expect(dupResult.decisions.filter((d) => d.kind === "rebind_transition")).toHaveLength(0);
    expect(coveredMissingTransitions([rebind1, missingCovered, rebind2], dupAnswers, deps, optionGroups)).toEqual({});

    // 3. Valid non-duplicate: rebind1 covers missingCovered, missingOtherScene is NOT silently dropped, missingUnmatched needs own answer
    const validPartial = evaluateManualDecisions(
      [rebind1, missingCovered, missingUnmatched, missingOtherScene],
      { [rebind1.key]: dupAnswers[rebind1.key] },
      deps,
      optionGroups,
    );
    expect(validPartial.issues).toHaveLength(2);
    expect(validPartial.issues.map((i) => i.conflictKey)).toEqual([missingUnmatched.key, missingOtherScene.key]);

    const bothResolved = evaluateManualDecisions(
      [rebind1, missingCovered, missingUnmatched],
      { [rebind1.key]: dupAnswers[rebind1.key], [missingUnmatched.key]: dupAnswers[missingUnmatched.key] },
      deps,
      optionGroups,
    );
    expect(bothResolved.issues).toEqual([]);
    expect(bothResolved.decisions).toEqual([
      {
        kind: "rebind_transition",
        conflict_key: rebind1.key,
        expected: { from_node_id: "n1", to_node_id: "n2_end_a", trigger: { kind: "approach", approach_id: "ap_old", outcome: "success" } },
        approach_id: "ap_new",
        outcome: "success",
        target: { kind: "existing", node_id: "n2_end_a" },
      },
      {
        kind: "add_transition",
        conflict_key: missingUnmatched.key,
        transition_id: "t_other_fail",
        target: { kind: "existing", node_id: "n2_end_b" },
      },
    ]);
  });
});
