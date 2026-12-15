"""PR 3: hand-picked linked graph edits are staged atomically."""

import copy
import json

import pytest
from pydantic import TypeAdapter

from app.agents.llm import ScriptedLLM
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.graph_edit.analyze import analyze_graph_edit
from app.core.authoring.graph_edit.operations import (
    AddTransitionDecision,
    ExistingTarget,
    ManualDecision,
    NewEndingTarget,
)
from app.core.authoring.graph_edit.transaction import plan_manual_graph_edit
from tests.corvus_fixture import CLUE_ID, OLD_PROBE_ID, SELECTED_SCENE_ID, corvus_document, selected_node


def _add_approach(document, approach_id):
    node = copy.deepcopy(selected_node(document))
    added = copy.deepcopy(node["approaches"][0])
    added.update(id=approach_id, title="Отказаться помогать", check=None, on_success=[], on_failure=[])
    node["approaches"].append(added)
    return node


def _transaction(document, node):
    context = {
        "node_id": SELECTED_SCENE_ID,
        "text": json.dumps(node, ensure_ascii=False),
        "request_id": "manual-corvus",
    }
    analysis = analyze_graph_edit(
        document, node_id=SELECTED_SCENE_ID, text=context["text"],
        request_id=context["request_id"], base_revision=0,
    )
    return context, analysis


def _ending_decision(conflict):
    assert conflict["code"] == "missing_transition"
    return AddTransitionDecision(
        kind="add_transition",
        conflict_key=conflict["key"],
        transition_id="t_refuse_help",
        target=NewEndingTarget(
            kind="new_ending",
            node_id="ending_refuse_help",
            title="Отказ от помощи",
            description="Корвус убирает договор.",
            branch_id=None,
        ),
    )


def test_stage_new_ending_and_transition_without_mutating_working_graph():
    document = corvus_document()
    before = copy.deepcopy(document)
    node = _add_approach(document, "ap_refuse_help")
    context, analysis = _transaction(document, node)
    [conflict] = analysis["conflicts"]
    decision = _ending_decision(conflict)

    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=[decision])

    assert result["status"] == "ready", result
    assert result["conflicts"] == result["questions"] == []
    assert document == before
    candidate = result["candidate_document"]
    assert validate_adventure(candidate) == []
    assert selected_node(candidate) == node
    adventure = candidate["adventure"]
    assert adventure["turns"][2]["nodes"][:-1] == before["adventure"]["turns"][2]["nodes"]
    assert adventure["turns"][2]["nodes"][-1]["id"] == "ending_refuse_help"
    assert adventure["transitions"][:-1] == before["adventure"]["transitions"]
    assert adventure["transitions"][-1] == {
        "id": "t_refuse_help",
        "from_node_id": SELECTED_SCENE_ID,
        "to_node_id": "ending_refuse_help",
        "trigger": {"kind": "approach", "approach_id": "ap_refuse_help", "outcome": "success"},
    }


@pytest.mark.parametrize("related", [False, True])
def test_manual_keeps_unrelated_validation_errors_separate_from_blocking_errors(related):
    document = corvus_document()
    edge_id = "t1_probe_fail" if related else "t2_unm"
    old_edges = {t["id"]: t for t in document["adventure"]["transitions"]}
    old_edges[edge_id]["to_node_id"] = "missing_destination"
    edited = _add_approach(document, "ap_refuse_help")
    del edited["fallback"]  # Removing edges shifts the unrelated edge's path index in C.
    context, analysis = _transaction(document, edited)
    decisions = [
        _ending_decision(c) if c["code"] == "missing_transition" else TypeAdapter(ManualDecision).validate_python({
            "kind": "remove_transition", "conflict_key": c["key"],
            "expected": {k: v for k, v in old_edges[c["entity"]["transition_id"]].items() if k != "id"},
        }) for c in analysis["conflicts"]
    ]
    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=decisions)
    if related:
        assert result["status"] == "validation_failed"
        assert result["operations"] == [] and result["candidate_document"] is None
    else:
        assert result["status"] == "ready", result["issues"]
        assert result["candidate_document"] is not None
    [issue] = [i for i in result["issues"] if "missing_destination" in i["message"]]
    assert issue["related"] is related
    assert issue["details"]["baseline"] is True


@pytest.mark.parametrize("case", ["invalid_last_target", "duplicate_id", "missing_decision", "stale"])
def test_manual_failure_keeps_entire_graph_unchanged(case):
    document = corvus_document()
    before = copy.deepcopy(document)
    node = _add_approach(document, "ap_refuse_help")
    extra = {**node["approaches"][-1], "id": "ap_walk_away"}
    node["approaches"].append(extra)
    context, analysis = _transaction(document, node)
    first, second = analysis["conflicts"]
    decisions = [_ending_decision(first)]
    snapshot = analysis["snapshot"]
    if case != "missing_decision":
        decisions.append(AddTransitionDecision(
            kind="add_transition",
            conflict_key=second["key"],
            transition_id="t_refuse_help" if case == "duplicate_id" else "t_walk_away",
            target=ExistingTarget(kind="existing", node_id="n3_end" if case == "invalid_last_target" else "n2_end"),
        ))
    if case == "stale":
        context["text"] += "\n"

    result = plan_manual_graph_edit(document, **context, expected_snapshot=snapshot, decisions=decisions)

    assert result["status"] == ("stale" if case == "stale" else "needs_clarification")
    assert result["candidate_document"] is None and result["operations"] == []
    assert document == before


def test_manual_cannot_activate_another_transition_by_creating_its_missing_target():
    document = corvus_document()
    transition = next(t for t in document["adventure"]["transitions"] if t["id"] == "t1_probe_ok")
    transition["to_node_id"] = "ending_refuse_help"
    before = copy.deepcopy(document)
    context, analysis = _transaction(document, _add_approach(document, "ap_refuse_help"))
    conflict = next(c for c in analysis["conflicts"] if c["code"] == "missing_transition")

    result = plan_manual_graph_edit(
        document, **context, expected_snapshot=analysis["snapshot"], decisions=[_ending_decision(conflict)],
    )

    assert result["status"] == "needs_clarification"
    assert result["candidate_document"] is None and result["operations"] == []
    assert any("t1_probe_ok" in issue["message"] for issue in result["issues"])
    assert document == before


def test_manual_cannot_activate_an_existing_transition_without_a_decision():
    document = corvus_document()
    document["adventure"]["transitions"].append({
        "id": "t_hidden_refusal",
        "from_node_id": SELECTED_SCENE_ID,
        "to_node_id": "n2_end",
        "trigger": {"kind": "approach", "approach_id": "ap_refuse_help", "outcome": "success"},
    })
    before = copy.deepcopy(document)
    context, analysis = _transaction(document, _add_approach(document, "ap_refuse_help"))

    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=[])

    assert result["status"] == "needs_clarification"
    assert result["candidate_document"] is None and result["operations"] == []
    assert any("t_hidden_refusal" in issue["message"] for issue in result["issues"])
    assert document == before


def test_manual_api_returns_checked_candidate_without_calling_model(client, admin):
    document = corvus_document()
    node = _add_approach(document, "ap_refuse_help")
    context, analysis = _transaction(document, node)
    [conflict] = analysis["conflicts"]
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm
    response = client.post("/api/author/adventure-assistant/messages", headers=admin, json={
        "source": {"kind": "preview", "document": document},
        "node_id": SELECTED_SCENE_ID,
        "message": "Проверить согласованные связи",
        "graph_edit": {
            "mode": "manual",
            "text": context["text"],
            "request_id": "preview-manual",
            "expected_snapshot": analysis["snapshot"],
            "decisions": [_ending_decision(conflict).model_dump(mode="json")],
        },
    })

    assert response.status_code == 200, response.text
    graph_edit = response.json()["graph_edit"]
    assert graph_edit["request_id"] == "preview-manual"
    assert graph_edit["status"] == "ready"
    assert validate_adventure(graph_edit["candidate_document"]) == []
    assert llm.requests == []


@pytest.mark.parametrize("stale_trigger", [False, True])
def test_manual_rebinds_and_removes_fallback_edges_atomically(stale_trigger):
    from app.core.authoring.graph_edit.operations import (
        ExpectedTransition,
        RebindTransitionDecision,
        RemoveTransitionDecision,
    )

    document = corvus_document()
    before = copy.deepcopy(document)
    edited = _add_approach(document, "ap_refuse_help")
    del edited["fallback"]
    context, analysis = _transaction(document, edited)
    fallback_conflicts = {
        c["entity"]["transition_id"]: c for c in analysis["conflicts"] if c["code"] == "transition_missing_action"
    }
    assert set(fallback_conflicts) == {"t1_fb_ok", "t1_fb_fail"}
    old = {t["id"]: t for t in document["adventure"]["transitions"]}

    def expected(transition_id):
        return ExpectedTransition.model_validate({k: v for k, v in old[transition_id].items() if k != "id"})

    stale = expected("t1_fb_fail")
    if stale_trigger:
        stale = stale.model_copy(update={"to_node_id": "n2_end"})
    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=[
        RebindTransitionDecision(
            kind="rebind_transition", conflict_key=fallback_conflicts["t1_fb_ok"]["key"],
            expected=expected("t1_fb_ok"), approach_id="ap_refuse_help", outcome="success",
            target=ExistingTarget(kind="existing", node_id="n2_end"),
        ),
        RemoveTransitionDecision(
            kind="remove_transition", conflict_key=fallback_conflicts["t1_fb_fail"]["key"], expected=stale,
        ),
    ])

    assert document == before
    if stale_trigger:
        assert result["status"] == "needs_clarification"
        assert result["operations"] == [] and result["candidate_document"] is None
        return
    assert result["status"] == "ready", result["issues"]
    candidate = result["candidate_document"]
    assert validate_adventure(candidate) == []
    assert selected_node(candidate) == edited
    assert candidate["adventure"]["transitions"] == [
        {**t, "trigger": {"kind": "approach", "approach_id": "ap_refuse_help", "outcome": "success"}}
        if t["id"] == "t1_fb_ok" else t
        for t in before["adventure"]["transitions"] if t["id"] != "t1_fb_fail"
    ]
    preview = result["preview"]
    assert [row["kind"] for row in preview["author"] if row["path"].endswith(".fallback")] == ["removed"]
    edges = {row["entity_id"]: row for row in preview["links"] if row["entity_id"]}
    assert set(edges) == {"t1_fb_ok", "t1_fb_fail"}
    assert edges["t1_fb_ok"]["before"] == old["t1_fb_ok"]
    assert edges["t1_fb_ok"]["after"]["trigger"]["approach_id"] == "ap_refuse_help"
    assert edges["t1_fb_fail"]["kind"] == "removed"
    assert edges["t1_fb_fail"]["before"] == old["t1_fb_fail"]
    assert edges["t1_fb_fail"]["after"] is None
    assert preview["total"] == [*preview["author"], *preview["links"]]


@pytest.mark.parametrize("approve_effect", [True, False])
def test_clue_source_and_effect_require_joint_authorization(approve_effect):
    document = corvus_document()
    before = copy.deepcopy(document)
    edited = copy.deepcopy(selected_node(document))
    old_probe = next(a for a in edited["approaches"] if a["id"] == OLD_PROBE_ID)
    old_probe["on_success"] = []
    replacement = edited["approaches"][0]["id"]
    context, analysis = _transaction(document, edited)
    [conflict] = analysis["conflicts"]
    assert conflict["code"] == "clue_source_not_revealed"
    decision = TypeAdapter(ManualDecision).validate_python({
        "kind": "rebind_clue_source", "conflict_key": conflict["key"],
        "expected": {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_PROBE_ID},
        "approach_id": replacement, "outcome": "success", "allow_add_effect": approve_effect,
    })
    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=[decision])
    assert document == before
    if not approve_effect:
        assert result["status"] == "needs_clarification"
        assert result["candidate_document"] is None and result["operations"] == []
        return
    assert result["status"] == "ready", result["issues"]
    candidate = result["candidate_document"]
    assert validate_adventure(candidate) == []
    expected_node = copy.deepcopy(edited)
    expected_node["approaches"][0]["on_success"].append({"kind": "reveal_clue", "target_id": CLUE_ID})
    assert selected_node(candidate) == expected_node
    [new_source] = candidate["adventure"]["clues"][0]["sources"]
    assert new_source == {"node_id": SELECTED_SCENE_ID, "approach_id": replacement}


@pytest.mark.parametrize("stale_step", [False, True])
def test_route_step_rebind_targets_the_expected_reference(stale_step):
    document = corvus_document()
    route = document["adventure"]["tasks"][0]["routes"][0]
    route["steps"].append({"node_id": SELECTED_SCENE_ID, "approach_id": "$improvised"})
    before = copy.deepcopy(document)
    edited = copy.deepcopy(selected_node(document))
    del edited["fallback"]
    context, analysis = _transaction(document, edited)
    conflict = next(c for c in analysis["conflicts"] if c["code"] == "route_step_missing_action")
    route_decision = TypeAdapter(ManualDecision).validate_python({
        "kind": "rebind_route_step", "conflict_key": conflict["key"],
        "expected": {"node_id": SELECTED_SCENE_ID, "approach_id": "$unmatched" if stale_step else "$improvised"},
        "approach_id": OLD_PROBE_ID,
    })
    original_edges = {t["id"]: t for t in document["adventure"]["transitions"]}
    edge_decisions = [
        TypeAdapter(ManualDecision).validate_python({
            "kind": "remove_transition", "conflict_key": c["key"],
            "expected": {k: v for k, v in original_edges[c["entity"]["transition_id"]].items() if k != "id"},
        }) for c in analysis["conflicts"] if c["code"] == "transition_missing_action"
    ]
    result = plan_manual_graph_edit(
        document, **context, expected_snapshot=analysis["snapshot"], decisions=[*edge_decisions, route_decision],
    )
    assert document == before
    if stale_step:
        assert result["status"] == "needs_clarification"
        assert result["candidate_document"] is None and result["operations"] == []
        return
    assert result["status"] == "ready", result["issues"]
    candidate = result["candidate_document"]
    assert validate_adventure(candidate) == []
    assert candidate["adventure"]["tasks"][0]["routes"][0]["steps"] == [
        route["steps"][0], {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_PROBE_ID},
    ]


def test_manual_decision_rejects_coerced_effect_consent():
    with pytest.raises(ValueError):
        TypeAdapter(ManualDecision).validate_python({
            "kind": "rebind_clue_source", "conflict_key": "clue:key",
            "expected": {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_PROBE_ID},
            "approach_id": "app_t00_accept_clean", "outcome": "success", "allow_add_effect": "yes",
        })


def test_retained_dangling_route_step_is_not_activated_without_a_decision():
    document = corvus_document()
    route = document["adventure"]["tasks"][0]["routes"][0]
    route["steps"].append({"node_id": SELECTED_SCENE_ID, "approach_id": "ap_hidden"})
    before = copy.deepcopy(document)
    node = _add_approach(document, "ap_hidden")
    context, analysis = _transaction(document, node)
    conflict = next(c for c in analysis["conflicts"] if c["code"] == "missing_transition")
    result = plan_manual_graph_edit(
        document, **context, expected_snapshot=analysis["snapshot"], decisions=[_ending_decision(conflict)],
    )
    assert result["status"] == "needs_clarification"
    assert result["candidate_document"] is None and result["operations"] == []
    assert any("ap_hidden" in issue["message"] for issue in result["issues"])
    assert document == before


def test_manual_fails_closed_on_unsupported_baseline_transition_id():
    document = corvus_document()
    long_id = "x" * 129
    old_edges = {t["id"]: t for t in document["adventure"]["transitions"]}
    old_edges["t1_fb_fail"]["id"] = long_id
    old_edges = {t["id"]: t for t in document["adventure"]["transitions"]}
    node = _add_approach(document, "ap_refuse_help")
    del node["fallback"]
    context, analysis = _transaction(document, node)
    decisions = [
        _ending_decision(c) if c["code"] == "missing_transition" else TypeAdapter(ManualDecision).validate_python({
            "kind": "remove_transition", "conflict_key": c["key"],
            "expected": {k: v for k, v in old_edges[c["entity"]["transition_id"]].items() if k != "id"},
        }) for c in analysis["conflicts"]
    ]
    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=decisions)
    assert result["status"] == "needs_clarification"
    assert result["candidate_document"] is None and result["operations"] == []
    assert any(issue["code"] == "manual_decision" for issue in result["issues"])


def test_unrelated_error_on_another_step_of_same_route_does_not_block():
    document = corvus_document()
    route = document["adventure"]["tasks"][0]["routes"][0]
    route["steps"].append({"node_id": "scene_corvus_mirror", "approach_id": "unknown_ap"})
    node = copy.deepcopy(selected_node(document))
    node["title"] += " (уточнено)"
    context, analysis = _transaction(document, node)
    assert analysis["status"] == "analyzed"
    result = plan_manual_graph_edit(document, **context, expected_snapshot=analysis["snapshot"], decisions=[])
    assert result["status"] == "ready", result["issues"]
    [issue] = [i for i in result["issues"] if "unknown_ap" in i["message"]]
    assert issue["related"] is False and issue["details"]["baseline"] is True


def test_manual_duplicate_transition_id_group_cannot_activate_foreign_record():
    document = corvus_document()
    foreign_scene = copy.deepcopy(selected_node(document))
    foreign_scene.update({"id": "scene_foreign", "title": "Чужая сцена"})
    foreign_scene["approaches"] = [copy.deepcopy(foreign_scene["approaches"][0])]
    foreign_scene["approaches"][0].update({
        "id": "ap_foreign", "title": "Чужой способ", "check": {"trait": "int", "difficulty": 11},
        "on_success": [], "on_failure": [],
    })
    foreign_scene.pop("fallback", None)
    next(turn for turn in document["adventure"]["turns"] if turn["number"] == 1)["nodes"].append(foreign_scene)
    document["adventure"]["transitions"].append({
        "id": "t1_accept_ok",
        "from_node_id": "scene_foreign",
        "to_node_id": "ending_refuse_help",
        "trigger": {"kind": "approach", "approach_id": "ap_foreign", "outcome": "success"},
    })
    before = copy.deepcopy(document)
    context, analysis = _transaction(document, _add_approach(document, "ap_refuse_help"))
    conflict = next(c for c in analysis["conflicts"] if c["code"] == "missing_transition")

    result = plan_manual_graph_edit(
        document, node_id=context["node_id"], text=context["text"],
        request_id=context["request_id"], expected_snapshot=analysis["snapshot"],
        decisions=[_ending_decision(conflict)],
    )

    assert result["status"] == "needs_clarification"
    assert result["candidate_document"] is None and result["operations"] == []
    assert any("t1_accept_ok" in issue["message"] for issue in result["issues"])
    assert document == before


def test_guard_retained_transition_bindings_handles_missing_id_and_malformed_sibling():
    from app.core.authoring.graph_edit.constraints import (
        TransactionConflict,
        guard_retained_transition_bindings,
    )
    from tests.corvus_fixture import OLD_ACCEPT_ID

    document = corvus_document()
    document["adventure"]["transitions"].extend([
        {"id": "t_malformed", "from_node_id": SELECTED_SCENE_ID, "trigger": "not-a-dict"},
        {
            "from_node_id": SELECTED_SCENE_ID,
            "to_node_id": "ending_refuse_help",
            "trigger": {"kind": "approach", "approach_id": OLD_ACCEPT_ID, "outcome": "success"},
        },
    ])
    candidate = copy.deepcopy(document)
    ending_node = copy.deepcopy(candidate["adventure"]["turns"][2]["nodes"][0])
    ending_node["id"] = "ending_refuse_help"
    candidate["adventure"]["turns"][2]["nodes"].append(ending_node)

    with pytest.raises(TransactionConflict) as exc_info:
        guard_retained_transition_bindings(document, candidate)
    assert exc_info.value.code == "retained_binding_activated"


def test_manual_unrelated_broken_duplicate_transition_id_preserves_preview():
    document = corvus_document()
    foreign_scene = copy.deepcopy(selected_node(document))
    foreign_scene.update({"id": "scene_foreign", "title": "Чужая сцена"})
    foreign_scene["approaches"] = [copy.deepcopy(foreign_scene["approaches"][0])]
    foreign_scene["approaches"][0].update({
        "id": "ap_foreign", "title": "Чужой способ", "check": {"trait": "int", "difficulty": 11},
        "on_success": [], "on_failure": [],
    })
    foreign_scene.pop("fallback", None)
    next(turn for turn in document["adventure"]["turns"] if turn["number"] == 1)["nodes"].append(foreign_scene)
    document["adventure"]["transitions"].extend([
        {
            "id": "t_foreign_dup",
            "from_node_id": "scene_foreign",
            "to_node_id": "n2_end",
            "trigger": {"kind": "approach", "approach_id": "ap_foreign", "outcome": "success"},
        },
        {
            "id": "t_foreign_dup",
            "from_node_id": "scene_foreign",
            "to_node_id": "missing_unrelated_forever",
            "trigger": {"kind": "approach", "approach_id": "ap_foreign", "outcome": "failure"},
        },
    ])
    context, analysis = _transaction(document, _add_approach(document, "ap_refuse_help"))
    conflict = next(c for c in analysis["conflicts"] if c["code"] == "missing_transition")

    result = plan_manual_graph_edit(
        document, node_id=context["node_id"], text=context["text"],
        request_id=context["request_id"], expected_snapshot=analysis["snapshot"],
        decisions=[_ending_decision(conflict)],
    )

    assert result["status"] == "ready", result["issues"]
    assert result["preview"] is not None
    assert result["candidate_document"] is not None
    assert any(issue["related"] is False for issue in result["issues"])


def test_manual_canonicalizes_candidate_and_operations_regardless_of_decision_order():
    document = corvus_document()
    node = _add_approach(document, "ap_refuse_help")
    extra = {**node["approaches"][-1], "id": "ap_walk_away", "title": "Уйти молча"}
    node["approaches"].append(extra)
    context, analysis = _transaction(document, node)
    by_approach = {
        c["entity"]["approach_id"]: c for c in analysis["conflicts"] if c["code"] == "missing_transition"
    }
    d_refuse = AddTransitionDecision(
        kind="add_transition",
        conflict_key=by_approach["ap_refuse_help"]["key"],
        transition_id="t_refuse_help",
        target=NewEndingTarget(
            kind="new_ending",
            node_id="ending_z_refuse",
            title="Отказ",
            description="Конец Z.",
            branch_id=None,
        ),
    )
    d_walk = AddTransitionDecision(
        kind="add_transition",
        conflict_key=by_approach["ap_walk_away"]["key"],
        transition_id="t_walk_away",
        target=NewEndingTarget(
            kind="new_ending",
            node_id="ending_a_walk",
            title="Уход",
            description="Конец A.",
            branch_id=None,
        ),
    )

    res_ab = plan_manual_graph_edit(
        document, **context, expected_snapshot=analysis["snapshot"], decisions=[d_refuse, d_walk],
    )
    res_ba = plan_manual_graph_edit(
        document, **context, expected_snapshot=analysis["snapshot"], decisions=[d_walk, d_refuse],
    )

    assert res_ab["status"] == "ready" and res_ba["status"] == "ready"
    assert res_ab["operations"] == res_ba["operations"]
    assert json.dumps(res_ab["candidate_document"], ensure_ascii=False) == json.dumps(
        res_ba["candidate_document"], ensure_ascii=False,
    )
