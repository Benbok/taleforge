"""Tests for unified Adventure Assistant proposal engine and POST /adventure-assistant/proposals."""

from __future__ import annotations

import asyncio
import copy
import json
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import func, select

from app.agents.llm import LLMError, LLMQuotaError, ScriptedLLM
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.graph_edit.executor import execute_operations
from app.core.authoring.graph_edit.operations import SetApproachField, SetNodeField, SetNpcLine
from app.db.models import AuthorProject, Campaign, ImportedAdventureDraftRevision, LlmCall
from tests.conftest import login
from tests.corvus_fixture import OLD_ACCEPT_ID, SELECTED_SCENE_ID, corvus_document, selected_node
from tests.test_adventure_drafts import second_admin, technical_v2_graph

PROPOSALS_URL = "/api/author/adventure-assistant/proposals"
APP_HELP_ID = "app_t01_help_without_contract"
APP_REFUSE_ID = "app_t01_refuse_to_help"


def _count(client, model) -> int:
    async def go() -> int:
        async with client.app.state.sessionmaker() as s:
            return int(await s.scalar(select(func.count()).select_from(model)) or 0)

    return asyncio.run(go())


def _llm_calls(client) -> list[LlmCall]:
    async def go() -> list[LlmCall]:
        async with client.app.state.sessionmaker() as s:
            return list(await s.scalars(select(LlmCall).order_by(LlmCall.created_at)))

    return asyncio.run(go())


def _corvus_with_missing_and_invalid_transitions() -> dict:
    """Corvus fixture with auto approach (no check) having invalid failure transition + 2 unlinked approaches."""
    doc = corvus_document()
    scene = selected_node(doc)
    accept = next(ap for ap in scene["approaches"] if ap["id"] == OLD_ACCEPT_ID)
    accept["check"] = None
    accept["on_failure"] = []
    # Remove retry_of on mirror scene so accept check=None does not fail retry validation.
    doc["adventure"]["turns"][2]["nodes"][1]["approaches"][0].pop("retry_of", None)

    scene["approaches"].extend([
        {
            "id": APP_HELP_ID,
            "title": "Помочь без договора",
            "description": "Согласиться помочь Корвусу без подписания бумаг.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": None,
            "on_success": [],
            "on_failure": [],
        },
        {
            "id": APP_REFUSE_ID,
            "title": "Отказаться от сделки",
            "description": "Отвергнуть предложение Корвуса.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": None,
            "on_success": [],
            "on_failure": [],
        },
    ])
    return doc


def _create_draft(client, headers, doc: dict) -> tuple[str, int]:
    draft_id = str(uuid4())
    res = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=headers,
        json={"expected_revision": 0, "document": doc},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    return body["id"], body["revision"]


def _create_project(client, headers, doc: dict) -> tuple[str, int]:
    draft_id, rev = _create_draft(client, headers, doc)
    res = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=headers,
        json={"expected_revision": rev},
    )
    assert res.status_code == 200, res.text
    return res.json()["project_id"], rev


def test_corvus_unified_proposal_fixes_transitions_and_notes_in_one_plan(client, admin):
    doc = _corvus_with_missing_and_invalid_transitions()
    assert validate_adventure(doc)  # broken in effective draft
    campaigns_before = _count(client, Campaign)
    projects_before = _count(client, AuthorProject)
    revisions_before = _count(client, ImportedAdventureDraftRevision)

    new_notes = "Автоматическое согласие ведёт к n2_end. Помощь без договора — к n2_end, отказ — к scene_corvus_mirror."
    plan = {
        "message": (
            "Удалил недопустимый failure-переход автоматического способа, "
            "добавил недостающие переходы и обновил заметки."
        ),
        "question": None,
        "operations": [
            {"kind": "remove_transition", "transition_id": "t1_accept_fail"},
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": APP_HELP_ID,
                "outcome": "success",
                "to_node_id": "n2_end",
            },
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": APP_REFUSE_ID,
                "outcome": "success",
                "to_node_id": "scene_corvus_mirror",
                "transition_id": "tr_refuse_mirror",
            },
            {
                "kind": "set_node_field",
                "node_id": SELECTED_SCENE_ID,
                "field": "author_notes",
                "value": new_notes,
            },
        ],
    }
    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", plan)]},
        {"tool_calls": [("propose_adventure_edits", plan)]},
    ])
    client.app.state.studio_llm = llm

    payload = {
        "source": {"kind": "preview", "document": doc},
        "node_id": SELECTED_SCENE_ID,
        "message": "Исправь переходы автоматических способов и обнови заметки сцены.",
    }
    res1 = client.post(PROPOSALS_URL, headers=admin, json=payload)
    assert res1.status_code == 200, res1.text
    body1 = res1.json()
    assert body1["status"] == "proposal_ready"
    assert body1["node_id"] == SELECTED_SCENE_ID
    assert body1["base_revision"] == 0
    assert body1["issues"] == []

    proposal = body1["proposal"]
    assert proposal is not None
    assert proposal["scope"] == "document"
    assert proposal["remaining_issues"] == []

    candidate = proposal["candidate_document"]
    assert validate_adventure(candidate) == []
    assert selected_node(candidate)["author_notes"] == new_notes

    preview_by_path = {item["path"]: item for item in proposal["preview"]}
    assert preview_by_path["adventure.transitions[id=t1_accept_fail]"]["kind"] == "removed"
    assert preview_by_path["adventure.transitions[id=tr_refuse_mirror]"]["kind"] == "added"
    added_auto = [
        item for item in proposal["preview"]
        if item["kind"] == "added" and item["entity_id"] and item["entity_id"] != "tr_refuse_mirror"
    ]
    assert len(added_auto) == 1
    assert added_auto[0]["after"]["trigger"]["approach_id"] == APP_HELP_ID
    assert any(item["path"].endswith(".author_notes") and item["kind"] == "added" for item in proposal["preview"])

    # Repeat call stays read-only regarding revisions/campaigns and matches snapshot_token
    res2 = client.post(PROPOSALS_URL, headers=admin, json=payload)
    assert res2.status_code == 200, res2.text
    assert res2.json()["snapshot_token"] == body1["snapshot_token"]

    assert _count(client, Campaign) == campaigns_before
    assert _count(client, AuthorProject) == projects_before
    assert _count(client, ImportedAdventureDraftRevision) == revisions_before
    calls = _llm_calls(client)
    assert len(calls) == 2
    assert all(c.purpose == "adventure_assistant_proposal" for c in calls)


def test_ambiguous_target_returns_needs_clarification_and_empty_ops_returns_answered(client, admin):
    doc = _corvus_with_missing_and_invalid_transitions()
    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Цель отказа от сделки не указана.",
                        "question": "Куда должен вести отказ от сделки: в существующий финал n2_end или в новый финал?",
                        "operations": [],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Можно добавить ветвление через отдельный финал или сцену-зеркало.",
                        "question": None,
                        "operations": [],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm

    clarify = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Свяжи отказ с подходящей концовкой.",
        },
    )
    assert clarify.status_code == 200, clarify.text
    clarify_body = clarify.json()
    assert clarify_body["status"] == "needs_clarification"
    assert clarify_body["proposal"] is None
    assert "Куда должен вести отказ" in clarify_body["message"]

    answered = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Какие варианты тут вообще возможны?",
        },
    )
    assert answered.status_code == 200, answered.text
    answered_body = answered.json()
    assert answered_body["status"] == "answered"
    assert answered_body["proposal"] is None


@pytest.mark.parametrize(
    ("bad_op", "expected_code"),
    [
        (
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": OLD_ACCEPT_ID,
                "outcome": "failure",
                "to_node_id": "n2_end",
            },
            "invalid_outcome",
        ),
        (
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": APP_HELP_ID,
                "outcome": "success",
                "to_node_id": "nonexistent_node",
            },
            "invalid_target",
        ),
        (
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": OLD_ACCEPT_ID,
                "outcome": "success",
                "to_node_id": "n2_end",
            },
            "duplicate_transition",
        ),
        (
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": APP_HELP_ID,
                "outcome": "success",
                "to_node_id": "n2_end",
                "transition_id": "t1_accept_ok",
            },
            "duplicate_transition_id",
        ),
    ],
)
def test_invalid_plan_retries_once_and_returns_200_validation_failed(client, admin, bad_op, expected_code):
    doc = _corvus_with_missing_and_invalid_transitions()
    bad_plan = {"message": "Пробую применить переход.", "question": None, "operations": [bad_op]}
    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", bad_plan)]},
        {"tool_calls": [("propose_adventure_edits", bad_plan)]},
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь переход.",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "validation_failed"
    assert body["proposal"] is None
    assert any(issue["code"] == expected_code for issue in body["issues"])
    assert len(llm.requests) == 2

    retry_payload = json.loads(llm.requests[1]["messages"][1]["content"])
    assert any(err["code"] == expected_code for err in retry_payload["retry_feedback"]["errors"])


def test_question_with_operations_retries_and_succeeds_when_fixed(client, admin):
    doc = corvus_document()
    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "И правка, и вопрос.",
                        "question": "Подтвердить?",
                        "operations": [
                            {
                                "kind": "set_node_field",
                                "node_id": SELECTED_SCENE_ID,
                                "field": "title",
                                "value": "Новый заголовок",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Обновляю заголовок.",
                        "question": None,
                        "operations": [
                            {
                                "kind": "set_node_field",
                                "node_id": SELECTED_SCENE_ID,
                                "field": "title",
                                "value": "Новый заголовок",
                            }
                        ],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Смени заголовок.",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "proposal_ready"
    assert body["proposal"]["scope"] == "node"
    assert selected_node(body["proposal"]["candidate_document"])["title"] == "Новый заголовок"
    assert len(llm.requests) == 2


def test_content_operations_by_id_and_new_ending_with_transition(client, admin):
    doc = _corvus_with_missing_and_invalid_transitions()
    # Add a second NPC line so index-agnostic update of npc_1 vs npc_1 line works by ID/index.
    scene = selected_node(doc)
    scene["author_notes"] = "Старая заметка."

    # 1. Node-only content edits: set_node_field, set_npc_line, set_approach_field -> scope == "node"
    llm_node = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Обновил описание, реплику NPC и заголовок подхода.",
                        "operations": [
                            {
                                "kind": "set_node_field",
                                "node_id": SELECTED_SCENE_ID,
                                "field": "description",
                                "value": "Ветер приносит запах гари к столу Корвуса.",
                            },
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "line_index": 0,
                                "text": "Подписывай сейчас или уходи с пустыми руками.",
                            },
                            {
                                "kind": "set_approach_field",
                                "node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "field": "title",
                                "value": "Разорвать договор на месте",
                            },
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_node
    res_node = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Уточни тексты узла, реплику НПС и название отказа.",
        },
    )
    assert res_node.status_code == 200, res_node.text
    body_node = res_node.json()
    assert body_node["status"] == "proposal_ready"
    assert body_node["proposal"]["scope"] == "node"
    cand_scene = selected_node(body_node["proposal"]["candidate_document"])
    assert cand_scene["description"] == "Ветер приносит запах гари к столу Корвуса."
    assert cand_scene["npc_lines"] == [
        {"npc_id": "npc_1", "text": "Подписывай сейчас или уходи с пустыми руками."}
    ]
    refuse_ap = next(ap for ap in cand_scene["approaches"] if ap["id"] == APP_REFUSE_ID)
    assert refuse_ap["title"] == "Разорвать договор на месте"

    # 2. Cross-document edit: add_ending + add_transition + remove_transition + clear author_notes -> document scope
    llm_doc = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавил финал отказа и связал все переходы.",
                        "operations": [
                            {"kind": "remove_transition", "transition_id": "t1_accept_fail"},
                            {
                                "kind": "add_ending",
                                "node_id": "ending_ashes",
                                "title": "Пепелище вместо сделки",
                                "description": "Отряд уходит, оставив договор на столе.",
                                "turn": 2,
                                "branch_id": None,
                            },
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_HELP_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            },
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "outcome": "success",
                                "to_node_id": "ending_ashes",
                            },
                            {
                                "kind": "set_node_field",
                                "node_id": SELECTED_SCENE_ID,
                                "field": "author_notes",
                                "value": "",
                            },
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_doc
    res_doc = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Создай финал ending_ashes и свяжи переходы.",
        },
    )
    assert res_doc.status_code == 200, res_doc.text
    body_doc = res_doc.json()
    assert body_doc["status"] == "proposal_ready"
    assert body_doc["proposal"]["scope"] == "document"
    cand_doc = body_doc["proposal"]["candidate_document"]
    assert validate_adventure(cand_doc) == []
    assert "author_notes" not in selected_node(cand_doc)
    assert any(n["id"] == "ending_ashes" and n["kind"] == "ending" for n in cand_doc["adventure"]["turns"][2]["nodes"])


def test_forbidden_node_field_and_empty_value_rejected(client, admin):
    doc = corvus_document()
    bad_plan = {
        "message": "Пробую задать objective завязке.",
        "operations": [
            {"kind": "set_node_field", "node_id": "n0", "field": "objective", "value": "Цель завязки"},
            {"kind": "set_node_field", "node_id": SELECTED_SCENE_ID, "field": "title", "value": "   "},
        ],
    }
    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", bad_plan)]},
        {"tool_calls": [("propose_adventure_edits", bad_plan)]},
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": "n0",
            "message": "Обнови objective.",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "validation_failed"
    codes = {i["code"] for i in body["issues"]}
    assert "forbidden_field" in codes
    assert "empty_value" in codes


def test_opening_motivation_uses_player_facing_description_after_invalid_notes(client, admin):
    doc = corvus_document()
    opening = doc["adventure"]["turns"][0]["nodes"][0]
    opening_id = opening["id"]
    motivation = "Контракт оплачивает лечение семьи, а срок истекает на рассвете."
    wrong_op = {"kind": "set_node_field", "node_id": opening_id, "field": "author_notes", "value": motivation}
    correct_op = {**wrong_op, "field": "description", "value": f"{opening['description']} {motivation}"}
    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", {"message": "Уточнил мотив.", "operations": [wrong_op]})]},
        {"tool_calls": [("propose_adventure_edits", {"message": "Уточнил мотив.", "operations": [correct_op]})]},
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": opening_id,
            "message": "Нужна более подробная завязка сюжета: почему героям стоит выполнить контракт?",
        },
    )
    assert res.status_code == 200, res.text
    assert len(llm.requests) == 2
    scene_notes = {**wrong_op, "node_id": SELECTED_SCENE_ID}
    for request in llm.requests:
        schema = Draft202012Validator(request["tools"][0]["function"]["parameters"])
        assert not schema.is_valid({"message": "Уточнил мотив.", "operations": [wrong_op]})
        assert schema.is_valid({"message": "Уточнил мотив.", "operations": [correct_op, scene_notes]})
    feedback = json.loads(llm.requests[1]["messages"][1]["content"])["retry_feedback"]["errors"][0]
    assert feedback["code"] == "forbidden_field"
    assert opening_id in feedback["message"] and "description" in feedback["message"]
    assert res.json()["status"] == "proposal_ready"
    expected = copy.deepcopy(doc)
    expected["adventure"]["turns"][0]["nodes"][0]["description"] = correct_op["value"]
    assert res.json()["proposal"]["candidate_document"] == expected


def test_workspace_editor_text_node_and_document_and_author_protection(client, admin):
    saved_doc = corvus_document()
    draft_id, rev = _create_draft(client, admin, saved_doc)

    # Unsaved node edit in editor_text with trailing comma: author edited title & added approach without transition
    edited_node = copy.deepcopy(selected_node(saved_doc))
    edited_node["title"] = "Авторский заголовок в черновике"
    edited_node["approaches"].append({
        "id": APP_REFUSE_ID,
        "title": "Отказаться",
        "description": "Отказаться от сделки.",
        "location_ids": ["loc_a"],
        "requires": {"mode": "all", "predicates": []},
        "check": None,
        "on_success": [],
        "on_failure": [],
    })
    node_text_with_trailing_comma = json.dumps(edited_node, ensure_ascii=False, indent=2)[:-1] + ",\n}"

    # 1. Invalid JSON -> validation_failed with 0 LLM calls
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm
    broken = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Поправь сцену.",
            "workspace": {"scope": "node", "editor_text": '{"id": "scene_corvus_contract",'},
        },
    )
    assert broken.status_code == 200, broken.text
    assert broken.json()["status"] == "validation_failed"
    assert broken.json()["proposal"] is None
    assert llm.requests == []

    # 2. Check node scope with trailing comma keeps author title and added approach intact
    doc_in_editor = copy.deepcopy(saved_doc)
    doc_in_editor["adventure"]["turns"][2]["nodes"][1]["title"] = "Зеркальная сцена (правка автора)"
    doc_in_editor["adventure"]["transitions"] = [
        tr for tr in doc_in_editor["adventure"]["transitions"] if tr["id"] != "t1_probe_fail"
    ]
    # Note: deleting t1_probe_fail leaves a baseline validation error on old_probe failure, AND shifts indices!
    # Also add APP_REFUSE_ID in effective document:
    selected_node(doc_in_editor)["approaches"].append({
        "id": APP_REFUSE_ID,
        "title": "Отказаться",
        "description": "Отказаться от сделки.",
        "location_ids": ["loc_a"],
        "requires": {"mode": "all", "predicates": []},
        "check": None,
        "on_success": [],
        "on_failure": [],
    })
    doc_text = json.dumps(doc_in_editor, ensure_ascii=False, indent=2)[:-1] + ",\n}"

    # Attempt 1 tries to restore the author-removed transition t1_probe_fail -> blocked by author protection!
    restore_attempt = {
        "message": "Пытаюсь вернуть удалённый автором переход.",
        "operations": [
            {
                "kind": "add_transition",
                "from_node_id": SELECTED_SCENE_ID,
                "approach_id": "app_t00_probe_corvus",
                "outcome": "failure",
                "to_node_id": "scene_corvus_mirror",
                "transition_id": "t1_probe_fail",
            }
        ],
    }
    # Actually let's test author protection with a transition that wasn't already missing a validation error:
    # Suppose in saved_doc vs doc_in_editor, author ALSO edited t2_unm.to_node_id or kept valid doc,
    # and in node scope model receives edited_node in focus_node_context!
    # Let's test node scope with trailing comma first:
    llm_node = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавил переход для нового способа и заметку.",
                        "operations": [
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            },
                            {
                                "kind": "set_node_field",
                                "node_id": SELECTED_SCENE_ID,
                                "field": "author_notes",
                                "value": "Учтена правка автора.",
                            },
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_node
    res_node = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Свяжи новый способ с финалом и добавь заметку.",
            "workspace": {"scope": "node", "editor_text": node_text_with_trailing_comma},
        },
    )
    assert res_node.status_code == 200, res_node.text
    node_body = res_node.json()
    assert node_body["status"] == "proposal_ready"
    cand_node = selected_node(node_body["proposal"]["candidate_document"])
    assert cand_node["title"] == "Авторский заголовок в черновике"
    assert any(ap["id"] == APP_REFUSE_ID for ap in cand_node["approaches"])
    assert validate_adventure(node_body["proposal"]["candidate_document"]) == []

    # Also test document scope with trailing comma + remaining unrelated baseline validation issue + no-restore guard:
    llm_doc = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", restore_attempt)]},
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавил только переход для нового способа, не трогая ваши правки.",
                        "operations": [
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            }
                        ],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm_doc
    res_doc = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь переход для нового способа.",
            "workspace": {"scope": "document", "editor_text": doc_text},
        },
    )
    assert res_doc.status_code == 200, res_doc.text
    doc_body = res_doc.json()
    assert doc_body["status"] == "proposal_ready"
    assert len(llm_doc.requests) == 2
    retry_fb = json.loads(llm_doc.requests[1]["messages"][1]["content"])["retry_feedback"]
    assert any(err["code"] == "author_change_protected" for err in retry_fb["errors"])
    cand_doc2 = doc_body["proposal"]["candidate_document"]
    assert cand_doc2["adventure"]["turns"][2]["nodes"][1]["title"] == "Зеркальная сцена (правка автора)"
    assert not any(tr["id"] == "t1_probe_fail" for tr in cand_doc2["adventure"]["transitions"])
    assert len(doc_body["proposal"]["remaining_issues"]) == 1


def test_large_document_over_120k_uses_index_and_excerpts_and_applies_to_full_doc(client, admin):
    doc = _corvus_with_missing_and_invalid_transitions()
    long_opening_desc = "Подробная хроника событий. " * 6000
    doc["adventure"]["turns"][0]["nodes"][0]["description"] = long_opening_desc
    editor_text = json.dumps(doc, ensure_ascii=False)
    assert len(editor_text) > 120_000
    assert editor_text.index('"transitions"') > 120_000

    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Исправил все переходы на полном документе.",
                        "operations": [
                            {"kind": "remove_transition", "transition_id": "t1_accept_fail"},
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_HELP_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            },
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            },
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": technical_v2_graph()},
            "node_id": SELECTED_SCENE_ID,
            "message": "Почини переходы сцены Корвуса.",
            "workspace": {"scope": "document", "editor_text": editor_text},
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "proposal_ready"
    cand = body["proposal"]["candidate_document"]
    assert validate_adventure(cand) == []
    assert cand["adventure"]["turns"][0]["nodes"][0]["description"] == long_opening_desc

    sent_system = llm.requests[0]["messages"][0]["content"]
    sent_payload_raw = llm.requests[0]["messages"][1]["content"]
    sent_payload = json.loads(sent_payload_raw)
    assert len(sent_payload_raw) < 120_000
    assert sent_payload["editor_json_text_truncated"] is True
    assert sent_payload["editor_json_text"] is None
    assert "не обрезание" in sent_system.lower()
    assert any(n["id"] == SELECTED_SCENE_ID for n in sent_payload["reference_index"]["nodes"])
    assert any(tr["id"] == "t1_accept_fail" for tr in sent_payload["reference_index"]["transitions"])
    assert sent_payload["document_excerpts"]


def test_snapshot_token_changes_and_stale_revision_returns_409_and_provider_error_not_409(client, admin, root):
    doc = corvus_document()
    draft_id, draft_rev = _create_draft(client, admin, doc)
    project_id, proj_rev = _create_project(client, admin, doc)

    # 1. Stale draft revision -> 409
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm
    stale_draft = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": draft_rev + 1},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь.",
        },
    )
    assert stale_draft.status_code == 409

    # 2. Stale project revision -> 409
    stale_project = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "project", "project_id": project_id, "base_revision": proj_rev + 1},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь.",
        },
    )
    assert stale_project.status_code == 409

    # 3. Non-owner admin on project -> 404; non-admin player -> 403
    other = second_admin(client, root)
    foreign_project = client.post(
        PROPOSALS_URL,
        headers=other,
        json={
            "source": {"kind": "project", "project_id": project_id, "base_revision": proj_rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь.",
        },
    )
    assert foreign_project.status_code == 404

    created_player = client.post(
        "/api/admin/users",
        json={"name": "Игрок", "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert created_player.status_code == 201, created_player.text
    player = login(client, "Игрок", "secret1")
    non_admin = client.post(
        PROPOSALS_URL,
        headers=player,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь.",
        },
    )
    assert non_admin.status_code == 403

    # 4. Provider errors are never masked as 409
    class FailingLLM(ScriptedLLM):
        def __init__(self, exc: Exception) -> None:
            super().__init__([])
            self._exc = exc

        async def complete(self, messages, **kwargs):
            self.requests.append(list(messages))
            raise self._exc

    for exc, expected_status in [
        (LLMError("provider down"), 502),
        (LLMQuotaError(), 503),
        (TimeoutError("timeout"), 504),
    ]:
        client.app.state.studio_llm = FailingLLM(exc)
        err_res = client.post(
            PROPOSALS_URL,
            headers=admin,
            json={
                "source": {"kind": "preview", "document": doc},
                "node_id": SELECTED_SCENE_ID,
                "message": "Проверь.",
            },
        )
        assert err_res.status_code == expected_status

    # 5. snapshot_token changes when document, editor_text, or focus node changes; project returns base_revision
    reply = {"tool_calls": [("propose_adventure_edits", {"message": "Всё ок.", "operations": []})]}
    client.app.state.studio_llm = ScriptedLLM([reply, reply, reply, reply])

    base_req = {
        "source": {"kind": "project", "project_id": project_id, "base_revision": proj_rev},
        "node_id": SELECTED_SCENE_ID,
        "message": "Посмотри сцену.",
    }
    r1 = client.post(PROPOSALS_URL, headers=admin, json=base_req)
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["node_id"] == SELECTED_SCENE_ID
    assert b1["base_revision"] == proj_rev

    r_other_focus = client.post(PROPOSALS_URL, headers=admin, json={**base_req, "node_id": "scene_corvus_mirror"})
    assert r_other_focus.status_code == 200
    assert r_other_focus.json()["snapshot_token"] != b1["snapshot_token"]

    modified_doc = copy.deepcopy(doc)
    selected_node(modified_doc)["title"] = "Другое название"
    r_other_doc = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            **base_req,
            "source": {
                "kind": "project",
                "project_id": project_id,
                "base_revision": proj_rev,
                "document": modified_doc,
            },
        },
    )
    assert r_other_doc.status_code == 200
    assert r_other_doc.json()["snapshot_token"] != b1["snapshot_token"]

    r_editor = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            **base_req,
            "workspace": {"scope": "node", "editor_text": json.dumps(selected_node(modified_doc), ensure_ascii=False)},
        },
    )
    assert r_editor.status_code == 200
    assert r_editor.json()["snapshot_token"] not in {b1["snapshot_token"], r_other_doc.json()["snapshot_token"]}


def test_executor_content_operations_and_npc_line_append(client, admin):
    doc = corvus_document()
    selected_node(doc)["npc_lines"] = []
    before = copy.deepcopy(doc)

    candidate = execute_operations(
        doc,
        [
            SetNodeField(node_id=SELECTED_SCENE_ID, field="objective", value="Новая цель сцены"),
            SetNpcLine(node_id=SELECTED_SCENE_ID, npc_id="npc_1", line_index=None, text="Первая реплика"),
            SetApproachField(
                node_id=SELECTED_SCENE_ID,
                approach_id=OLD_ACCEPT_ID,
                field="description",
                value="Обновлённое описание подхода",
            ),
        ],
    )
    assert doc == before  # doc itself must not be mutated by execute_operations
    assert selected_node(doc)["npc_lines"] == []
    cand_scene = selected_node(candidate)
    assert cand_scene["objective"] == "Новая цель сцены"
    assert cand_scene["npc_lines"] == [{"npc_id": "npc_1", "text": "Первая реплика"}]
    assert cand_scene["approaches"][0]["description"] == "Обновлённое описание подхода"

    # API appends new NPC line when npc_lines is empty and rejects invalid NPC id
    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавляю первую реплику NPC.",
                        "operations": [
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "text": "Слушай внимательно.",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Неверный NPC.",
                        "operations": [
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_unknown",
                                "text": "Неверная реплика.",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Неверный NPC.",
                        "operations": [
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_unknown",
                                "text": "Неверная реплика.",
                            }
                        ],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm
    res_ok = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь реплику NPC-1.",
            "history": [{"role": "user", "content": "Ранее обсуждали тон NPC.", "node_id": "n0"}],
        },
    )
    assert res_ok.status_code == 200, res_ok.text
    assert res_ok.json()["status"] == "proposal_ready"
    assert selected_node(res_ok.json()["proposal"]["candidate_document"])["npc_lines"] == [
        {"npc_id": "npc_1", "text": "Слушай внимательно."}
    ]

    res_bad = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь реплику несуществующему NPC.",
        },
    )
    assert res_bad.status_code == 200
    assert res_bad.json()["status"] == "validation_failed"
    assert any(i["code"] == "unknown_npc" for i in res_bad.json()["issues"])


def test_author_protection_allows_targeted_edits_inside_author_added_or_recreated_containers(client, admin):
    from app.core.authoring.assistant_proposal import _check_author_protection

    saved_doc = corvus_document()
    draft_id, rev = _create_draft(client, admin, saved_doc)

    # (a) Author added a brand-new scene node in editor_text (unsaved) + set_node_field(author_notes)
    doc_with_new_node = copy.deepcopy(saved_doc)
    new_scene = copy.deepcopy(selected_node(saved_doc))
    new_scene["id"] = "scene_author_new"
    new_scene["title"] = "Сцена от автора"
    new_scene["description"] = "Автор только что добавил эту сцену в черновик."
    new_scene["objective"] = "Осмотреть комнату"
    new_scene["interaction_context"] = "Тишина в зале."
    new_scene.pop("author_notes", None)
    new_scene["npc_lines"] = [{"npc_id": "npc_1", "text": "Авторская реплика в новой сцене."}]
    new_scene["approaches"] = [
        {
            "id": "app_author_inspect",
            "title": "Осмотреть стол",
            "description": "Изучить бумаги.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": None,
            "on_success": [],
            "on_failure": [],
        }
    ]
    doc_with_new_node["adventure"]["turns"][1]["nodes"].append(new_scene)
    doc_with_new_node["adventure"]["transitions"].append({
        "id": "tr_author_new_ok",
        "from_node_id": "scene_author_new",
        "to_node_id": "n2_end",
        "trigger": {"kind": "approach", "approach_id": "app_author_inspect", "outcome": "success"},
    })
    new_node_editor_text = json.dumps(doc_with_new_node, ensure_ascii=False)

    llm_new_node = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавил заметку мастеру в новую сцену.",
                        "operations": [
                            {
                                "kind": "set_node_field",
                                "node_id": "scene_author_new",
                                "field": "author_notes",
                                "value": "Секретная подсказка для новой сцены.",
                            }
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_new_node
    res_new_node = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": "scene_author_new",
            "message": "Добавь заметку мастеру.",
            "workspace": {"scope": "document", "editor_text": new_node_editor_text},
        },
    )
    assert res_new_node.status_code == 200, res_new_node.text
    body_new_node = res_new_node.json()
    assert body_new_node["status"] == "proposal_ready", body_new_node
    cand_new_node = next(
        n for n in body_new_node["proposal"]["candidate_document"]["adventure"]["turns"][1]["nodes"]
        if n["id"] == "scene_author_new"
    )
    assert cand_new_node["author_notes"] == "Секретная подсказка для новой сцены."
    assert cand_new_node["title"] == "Сцена от автора"

    # (b) + (c1) Author added a new approach and a new npc_line in node scope -> set_approach_field + set_npc_line
    edited_scene = copy.deepcopy(selected_node(saved_doc))
    edited_scene["approaches"].append({
        "id": APP_REFUSE_ID,
        "title": "Черновой заголовок отказа",
        "description": "Отказаться от сделки.",
        "location_ids": ["loc_a"],
        "requires": {"mode": "all", "predicates": []},
        "check": None,
        "on_success": [],
        "on_failure": [],
    })
    edited_scene["npc_lines"].append({"npc_id": "npc_1", "text": "Черновая реплика от автора."})

    llm_node_added = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Обновил заголовок добавленного способа и текст новой реплики.",
                        "operations": [
                            {
                                "kind": "set_approach_field",
                                "node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "field": "title",
                                "value": "Отвергнуть сделку твёрдо",
                            },
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "line_index": 1,
                                "text": "Итоговая реплика Корвуса.",
                            },
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_node_added
    res_node_added = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Уточни заголовок нового подхода и вторую реплику NPC.",
            "workspace": {"scope": "node", "editor_text": json.dumps(edited_scene, ensure_ascii=False)},
        },
    )
    assert res_node_added.status_code == 200, res_node_added.text
    body_node_added = res_node_added.json()
    assert body_node_added["status"] == "proposal_ready", body_node_added
    cand_scene_added = selected_node(body_node_added["proposal"]["candidate_document"])
    assert cand_scene_added["approaches"][-1]["title"] == "Отвергнуть сделку твёрдо"
    assert cand_scene_added["approaches"][-1]["description"] == "Отказаться от сделки."
    assert cand_scene_added["npc_lines"][1] == {"npc_id": "npc_1", "text": "Итоговая реплика Корвуса."}

    # (c2) Author cleared/recreated npc_lines -> set_npc_line recreates/updates npc_lines cleanly
    scene_cleared_lines = copy.deepcopy(selected_node(saved_doc))
    scene_cleared_lines["npc_lines"] = []
    llm_recreate = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавил реплику заново.",
                        "operations": [
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "text": "Реплика после очистки контейнера.",
                            }
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_recreate
    res_recreate = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь реплику NPC.",
            "workspace": {"scope": "node", "editor_text": json.dumps(scene_cleared_lines, ensure_ascii=False)},
        },
    )
    assert res_recreate.status_code == 200, res_recreate.text
    body_recreate = res_recreate.json()
    assert body_recreate["status"] == "proposal_ready", body_recreate
    assert selected_node(body_recreate["proposal"]["candidate_document"])["npc_lines"] == [
        {"npc_id": "npc_1", "text": "Реплика после очистки контейнера."}
    ]

    # Also verify engine-level protection when npc_lines key was removed entirely and recreated by SetNpcLine
    doc_absent_lines = copy.deepcopy(saved_doc)
    selected_node(doc_absent_lines).pop("npc_lines", None)
    op_recreate_line = SetNpcLine(
        node_id=SELECTED_SCENE_ID,
        npc_id="npc_1",
        line_index=None,
        text="Восстановленная реплика.",
    )
    cand_recreate_lines = execute_operations(doc_absent_lines, [op_recreate_line])
    assert _check_author_protection(
        saved_doc,
        doc_absent_lines,
        cand_recreate_lines,
        [op_recreate_line],
    ) == []

    # (d) Unexempted fields inside the author-added node / sibling entity are still protected
    tampered_candidate = copy.deepcopy(body_new_node["proposal"]["candidate_document"])
    tampered_node = next(
        n for n in tampered_candidate["adventure"]["turns"][1]["nodes"] if n["id"] == "scene_author_new"
    )
    tampered_node["title"] = "Самовольно переписанный заголовок"
    reasons = _check_author_protection(
        saved_doc,
        doc_with_new_node,
        tampered_candidate,
        [SetNodeField(node_id="scene_author_new", field="author_notes", value="Секретная подсказка для новой сцены.")],
    )
    assert reasons
    assert any("title" in reason for reason in reasons)

    # Neighboring/sibling field edited by author is also still protected against unexempted modification
    tampered_sibling = copy.deepcopy(body_new_node["proposal"]["candidate_document"])
    selected_node(tampered_sibling)["title"] = "Затёртый соседний узел"
    doc_with_sibling_edit = copy.deepcopy(doc_with_new_node)
    selected_node(doc_with_sibling_edit)["title"] = "Правка автора в соседнем узле"
    sibling_reasons = _check_author_protection(
        saved_doc,
        doc_with_sibling_edit,
        tampered_sibling,
        [SetNodeField(node_id="scene_author_new", field="author_notes", value="Секретная подсказка для новой сцены.")],
    )
    assert sibling_reasons
    assert any("title" in reason for reason in sibling_reasons)

    # Legacy author_change_violations default remains exact-only (allow_ancestor_exempt=False)
    from app.core.authoring.graph_edit.changes import author_change_violations

    legacy_reasons = author_change_violations(
        saved_doc,
        doc_with_new_node,
        body_new_node["proposal"]["candidate_document"],
        exempt_paths=(("adventure", "turns", 1, "nodes", 2, "author_notes"),),
    )
    assert legacy_reasons


def test_schema_invalid_editor_text_and_damaged_source_never_500(client, admin, monkeypatch):
    valid_doc = corvus_document()
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm

    # 1. Node scope: schema-invalid approaches: [{}] -> 200 validation_failed, 0 LLM calls
    bad_node = copy.deepcopy(selected_node(valid_doc))
    bad_node["approaches"] = [{}]
    res_node = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": valid_doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь сцену.",
            "workspace": {"scope": "node", "editor_text": json.dumps(bad_node, ensure_ascii=False)},
        },
    )
    assert res_node.status_code == 200, res_node.text
    body_node = res_node.json()
    assert body_node["status"] == "validation_failed"
    assert body_node["proposal"] is None
    assert body_node["issues"]
    assert all(issue["code"] == "schema_invalid" for issue in body_node["issues"])
    assert llm.requests == []

    # 2. Document scope: minimal structure without required schema fields -> 200 validation_failed, 0 LLM calls
    bad_doc_text = json.dumps(
        {
            "schema_version": 2,
            "world": {},
            "adventure": {"turns": [{"number": 1, "nodes": [{"id": "n1"}]}], "transitions": []},
        },
        ensure_ascii=False,
    )
    res_doc = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": valid_doc},
            "node_id": "n1",
            "message": "Проверь документ.",
            "workspace": {"scope": "document", "editor_text": bad_doc_text},
        },
    )
    assert res_doc.status_code == 200, res_doc.text
    body_doc = res_doc.json()
    assert body_doc["status"] == "validation_failed"
    assert body_doc["proposal"] is None
    assert body_doc["issues"]
    assert all(issue["code"] == "schema_invalid" for issue in body_doc["issues"])
    assert llm.requests == []

    # 3. Damaged/incomplete source.document without workspace -> 422 (never 500)
    res_damaged_source = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {
                "kind": "preview",
                "document": {"schema_version": 2, "world": None, "adventure": {"turns": "bad"}},
            },
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь.",
        },
    )
    assert res_damaged_source.status_code == 422, res_damaged_source.text

    # 4. Damaged/incomplete source.document with valid document-scope editor_text -> 200 proposal_ready (never 500)
    llm_ok = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Обновил заметку.",
                        "operations": [
                            {
                                "kind": "set_node_field",
                                "node_id": SELECTED_SCENE_ID,
                                "field": "author_notes",
                                "value": "Заметка при повреждённом source.document.",
                            }
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm_ok
    res_damaged_baseline = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": {"schema_version": 2, "adventure": None}},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь заметку.",
            "workspace": {"scope": "document", "editor_text": json.dumps(valid_doc, ensure_ascii=False)},
        },
    )
    assert res_damaged_baseline.status_code == 200, res_damaged_baseline.text
    assert res_damaged_baseline.json()["status"] == "proposal_ready"

    # 5. Unexpected KeyError/TypeError in execute_operations retries once then returns 200 validation_failed
    from app.agents import adventure_proposal as ap_agent
    from app.core.authoring import assistant_proposal as ap_core

    def _boom_execute(*args, **kwargs):
        raise KeyError("unexpected_missing_key")

    monkeypatch.setattr(ap_core, "execute_operations", _boom_execute)
    exec_plan = {
        "message": "Пытаюсь обновить заметку.",
        "operations": [
            {"kind": "set_node_field", "node_id": SELECTED_SCENE_ID, "field": "author_notes", "value": "Заметка."}
        ],
    }
    llm_exec = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", exec_plan)]},
        {"tool_calls": [("propose_adventure_edits", exec_plan)]},
    ])
    client.app.state.studio_llm = llm_exec
    res_exec_err = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": valid_doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь заметку.",
        },
    )
    assert res_exec_err.status_code == 200, res_exec_err.text
    assert res_exec_err.json()["status"] == "validation_failed"
    assert any(issue["code"] == "execution_error" for issue in res_exec_err.json()["issues"])
    assert len(llm_exec.requests) == 2

    # 6. Unexpected TypeError in build_proposal_model_context returns 200 validation_failed without 500
    def _boom_ctx(*args, **kwargs):
        raise TypeError("unexpected_context_type")

    monkeypatch.setattr(ap_agent, "build_proposal_model_context", _boom_ctx)
    res_ctx_err = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": valid_doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь заметку.",
        },
    )
    assert res_ctx_err.status_code == 200, res_ctx_err.text
    assert res_ctx_err.json()["status"] == "validation_failed"
    assert any(issue["code"] == "invalid_document_context" for issue in res_ctx_err.json()["issues"])


def test_corvus_semantic_issues_still_reach_model_and_fix_succeeds_and_truncation_flag_consistent(client, admin):
    from app.core.authoring.adventure_document import validate_v2_schema

    doc = _corvus_with_missing_and_invalid_transitions()
    assert validate_v2_schema(doc) == []
    assert validate_adventure(doc)  # semantic/ref issues present

    # Pad a field so serialized document is 70k-90k (between 60k and 120k)
    doc["adventure"]["turns"][0]["nodes"][0]["description"] = "Подробное описание сцены. " * 2800
    editor_text = json.dumps(doc, ensure_ascii=False)
    assert 60_000 < len(editor_text) < 120_000

    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Исправил все переходы.",
                        "operations": [
                            {"kind": "remove_transition", "transition_id": "t1_accept_fail"},
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_HELP_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            },
                            {
                                "kind": "add_transition",
                                "from_node_id": SELECTED_SCENE_ID,
                                "approach_id": APP_REFUSE_ID,
                                "outcome": "success",
                                "to_node_id": "n2_end",
                            },
                        ],
                    },
                )
            ]
        }
    ])
    client.app.state.studio_llm = llm
    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Почини переходы Корвуса.",
            "workspace": {"scope": "document", "editor_text": editor_text},
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "proposal_ready"
    assert validate_adventure(body["proposal"]["candidate_document"]) == []
    sent_payload = json.loads(llm.requests[0]["messages"][1]["content"])
    # Consistency: when editor_json_text is omitted (>60k), editor_json_text_truncated must be True
    assert sent_payload["editor_json_text"] is None
    assert sent_payload["editor_json_text_truncated"] is True


def _corrupt_saved_draft_document(client, draft_id: str, document) -> None:
    from sqlalchemy import update

    async def go() -> None:
        async with client.app.state.sessionmaker() as s:
            await s.execute(
                update(ImportedAdventureDraftRevision)
                .where(ImportedAdventureDraftRevision.draft_id == draft_id)
                .values(document=document)
            )
            await s.commit()

    asyncio.run(go())


@pytest.mark.parametrize("source_kind", ["draft", "project"])
@pytest.mark.parametrize("corrupted_value", [{"world": {"locations": {"loc_a": "bad"}}}, None])
def test_corrupted_saved_revision_returns_409_before_llm(client, admin, source_kind, corrupted_value):
    doc = corvus_document()
    if source_kind == "draft":
        draft_id, rev = _create_draft(client, admin, doc)
        source = {"kind": "draft", "draft_id": draft_id, "base_revision": rev}
    else:
        draft_id, rev = _create_draft(client, admin, doc)
        promoted = client.post(
            f"/api/author/adventure-drafts/{draft_id}/project",
            headers=admin,
            json={"expected_revision": rev},
        )
        assert promoted.status_code == 200, promoted.text
        source = {"kind": "project", "project_id": promoted.json()["project_id"], "base_revision": rev}

    _corrupt_saved_draft_document(client, draft_id, corrupted_value)
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm

    for include_snapshot in (True, False):
        req_source = {**source, "document": doc} if include_snapshot else source
        res = client.post(
            PROPOSALS_URL,
            headers=admin,
            json={"source": req_source, "node_id": SELECTED_SCENE_ID, "message": "Проверь сцену."},
        )
        assert res.status_code == 409, res.text
        detail = res.json()["detail"]
        assert "поврежд" in detail["message"]
        assert detail["issues"]
    assert llm.requests == []


def test_draft_access_control_saved_fallback_and_history_limit(client, admin, root):
    doc = corvus_document()
    draft_id, rev = _create_draft(client, admin, doc)
    other = second_admin(client, root)

    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", {"message": "Заголовок ок.", "operations": []})]},
    ])
    client.app.state.studio_llm = llm

    # Foreign admin cannot read another author's draft -> 404 before LLM.
    foreign = client.post(
        PROPOSALS_URL,
        headers=other,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь сцену.",
        },
    )
    assert foreign.status_code == 404
    assert llm.requests == []

    # Owner without client snapshot uses saved draft revision.
    ok = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь сцену.",
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "answered"
    assert ok.json()["base_revision"] == rev

    # History over 20 entries is rejected with 422.
    too_long_history = [{"role": "user", "content": f"Шаг {i}"} for i in range(21)]
    too_long = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверь сцену.",
            "history": too_long_history,
        },
    )
    assert too_long.status_code == 422


def test_editor_text_and_model_tool_strict_json_guards(client, admin):
    from app.agents.llm import LLMReply, ToolCall, _parse_args

    doc = corvus_document()
    scene = selected_node(doc)
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm

    # Editor text with duplicate keys, lone surrogate, unsafe integer, precision-losing decimal -> validation_failed
    bad_texts = [
        '{"id": "scene_corvus_contract", "title": "A", "title": "B"}',
        '{"id": "scene_corvus_contract", "kind": "scene", "title": "Сцена \\ud800"}',
        json.dumps(scene, ensure_ascii=False).replace('"title":', '"unsafe": 9007199254740993, "title":', 1),
        json.dumps(scene, ensure_ascii=False).replace('"title":', '"unsafe": 9007199254740991.1, "title":', 1),
    ]
    for bad_text in bad_texts:
        res = client.post(
            PROPOSALS_URL,
            headers=admin,
            json={
                "source": {"kind": "preview", "document": doc},
                "node_id": SELECTED_SCENE_ID,
                "message": "Проверь сцену.",
                "workspace": {"scope": "node", "editor_text": bad_text},
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "validation_failed"
        assert res.json()["proposal"] is None
    assert llm.requests == []

    # Model raw tool arguments with duplicate keys, lone surrogate, precision-losing decimal -> retried & rejected
    bad_raw_args = [
        '{"message":"ok","operations":[],"operations":[]}',
        '{"message":"ok \\ud800","operations":[]}',
        (
            '{"message":"ok","operations":[{"kind":"add_ending","node_id":"e_bad",'
            '"title":"t","description":"d","turn":9007199254740991.1}]}'
        ),
    ]
    for raw_arguments in bad_raw_args:
        parsed_args = _parse_args(raw_arguments)
        client.app.state.studio_llm = ScriptedLLM([
            LLMReply(text="", tool_calls=[ToolCall("call_1", "propose_adventure_edits", parsed_args, raw_arguments)]),
            LLMReply(text="", tool_calls=[ToolCall("call_2", "propose_adventure_edits", parsed_args, raw_arguments)]),
        ])
        res = client.post(
            PROPOSALS_URL,
            headers=admin,
            json={"source": {"kind": "preview", "document": doc}, "node_id": SELECTED_SCENE_ID, "message": "Проверь."},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "validation_failed"
        assert body["proposal"] is None


def test_append_npc_line_preserves_existing_author_lines_and_supports_multiple_with_replace(client, admin):
    saved_doc = corvus_document()
    saved_doc["world"]["npcs"].append({
        "id": "npc_2",
        "title": "Стражник",
        "description": "Стоит у двери.",
        "location_id": "loc_a",
        "role": "Охрана",
        "motives": [],
        "attitude": 0,
        "known_fact_ids": [],
    })
    saved_doc["world"]["npcs"].append({
        "id": "npc_outsider",
        "title": "Посторонний",
        "description": "Не входит в сцену.",
        "location_id": "loc_a",
        "role": "Гость",
        "motives": [],
        "attitude": 0,
        "known_fact_ids": [],
    })
    saved_scene = selected_node(saved_doc)
    saved_scene["npc_ids"] = ["npc_1", "npc_2"]
    saved_scene["npc_lines"] = [
        {"npc_id": "npc_1", "text": "Старая реплика Корвуса."},
        {"npc_id": "npc_2", "text": "Старая реплика стража."},
    ]
    draft_id, rev = _create_draft(client, admin, saved_doc)

    # Author unsaved edit in editor_text changes npc_2 line and preserves npc_1 line.
    edited_scene = copy.deepcopy(saved_scene)
    edited_scene["npc_lines"][1]["text"] = "Авторская реплика стража."

    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Обновил первую реплику Корвуса и добавил две новые реплики.",
                        "operations": [
                            {
                                "kind": "set_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "line_index": 0,
                                "text": "Обновлённая реплика Корвуса.",
                            },
                            {
                                "kind": "append_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "text": "Дополнительная реплика Корвуса 1.",
                            },
                            {
                                "kind": "append_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_1",
                                "text": "Дополнительная реплика Корвуса 2.",
                            },
                        ],
                    },
                )
            ]
        },
        # Invalid NPC membership (npc_outsider in world, not in node.npc_ids) -> retried -> validation_failed
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавляю реплику постороннего.",
                        "operations": [
                            {
                                "kind": "append_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_outsider",
                                "text": "Меня нет в npc_ids.",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавляю реплику постороннего.",
                        "operations": [
                            {
                                "kind": "append_npc_line",
                                "node_id": SELECTED_SCENE_ID,
                                "npc_id": "npc_outsider",
                                "text": "Меня нет в npc_ids.",
                            }
                        ],
                    },
                )
            ]
        },
        # Ending node cannot have npc_lines -> forbidden_field with structured node_id
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавляю реплику в финал.",
                        "operations": [
                            {
                                "kind": "append_npc_line",
                                "node_id": "n2_end",
                                "npc_id": "npc_1",
                                "text": "Финальная реплика.",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавляю реплику в финал.",
                        "operations": [
                            {
                                "kind": "append_npc_line",
                                "node_id": "n2_end",
                                "npc_id": "npc_1",
                                "text": "Финальная реплика.",
                            }
                        ],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm

    res_ok = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Замени первую реплику Корвуса и допиши ему ещё две реплики.",
            "workspace": {"scope": "node", "editor_text": json.dumps(edited_scene, ensure_ascii=False)},
        },
    )
    assert res_ok.status_code == 200, res_ok.text
    body_ok = res_ok.json()
    assert body_ok["status"] == "proposal_ready", body_ok
    proposal = body_ok["proposal"]
    assert proposal["scope"] == "node"
    assert [op["kind"] for op in proposal["operations"]] == [
        "set_npc_line",
        "append_npc_line",
        "append_npc_line",
    ]
    cand = proposal["candidate_document"]
    assert validate_adventure(cand) == []
    assert selected_node(cand)["npc_lines"] == [
        {"npc_id": "npc_1", "text": "Обновлённая реплика Корвуса."},
        {"npc_id": "npc_2", "text": "Авторская реплика стража."},
        {"npc_id": "npc_1", "text": "Дополнительная реплика Корвуса 1."},
        {"npc_id": "npc_1", "text": "Дополнительная реплика Корвуса 2."},
    ]

    res_outsider = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь реплику от npc_outsider.",
        },
    )
    assert res_outsider.status_code == 200, res_outsider.text
    outsider_body = res_outsider.json()
    assert outsider_body["status"] == "validation_failed"
    assert any(i["code"] == "unknown_npc" and i.get("node_id") == SELECTED_SCENE_ID for i in outsider_body["issues"])

    res_ending = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Добавь реплику в финал n2_end.",
        },
    )
    assert res_ending.status_code == 200, res_ending.text
    ending_body = res_ending.json()
    assert ending_body["status"] == "validation_failed"
    assert any(i["code"] == "forbidden_field" and i.get("node_id") == "n2_end" for i in ending_body["issues"])


def test_redirect_transition_existing_and_new_ending_order_independent_and_author_protection(client, admin):
    doc = corvus_document()
    # This test changes the failure destination, not the retry approach that depends on it.
    doc["adventure"]["turns"][2]["nodes"][1]["approaches"][0].pop("retry_of")
    draft_id, rev = _create_draft(client, admin, doc)

    # 1. Redirect existing approach transition to existing next-turn node -> single RebindTransition + 1 changed delta
    # 2. Redirect existing approach transition to same-plan new_ending placed AFTER redirect in operations
    # 3. Redirect author-edited transition in editor_text -> blocked by author_change_protected
    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Перенаправил провал принятия на быстрый финал.",
                        "operations": [
                            {
                                "kind": "redirect_transition",
                                "transition_id": "t1_accept_fail",
                                "to_node_id": "n2_end",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Создал новый финал и перенаправил туда провал принятия.",
                        "operations": [
                            {
                                "kind": "redirect_transition",
                                "transition_id": "t1_accept_fail",
                                "to_node_id": "ending_broken_oath",
                            },
                            {
                                "kind": "add_ending",
                                "node_id": "ending_broken_oath",
                                "title": "Сломанная клятва",
                                "description": "Отряд отступает после срыва переговоров.",
                                "turn": 2,
                            },
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Пытаюсь перенаправить переход, изменённый автором.",
                        "operations": [
                            {
                                "kind": "redirect_transition",
                                "transition_id": "t1_accept_fail",
                                "to_node_id": "n2_end",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Пытаюсь перенаправить переход, изменённый автором.",
                        "operations": [
                            {
                                "kind": "redirect_transition",
                                "transition_id": "t1_accept_fail",
                                "to_node_id": "n2_end",
                            }
                        ],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm

    res_existing = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Направь провал принятия в n2_end.",
        },
    )
    assert res_existing.status_code == 200, res_existing.text
    body_existing = res_existing.json()
    assert body_existing["status"] == "proposal_ready", body_existing
    prop_existing = body_existing["proposal"]
    assert prop_existing["scope"] == "document"
    assert len(prop_existing["operations"]) == 1
    rebind_op = prop_existing["operations"][0]
    assert rebind_op["kind"] == "rebind_transition"
    assert rebind_op["transition_id"] == "t1_accept_fail"
    assert rebind_op["to_node_id"] == "n2_end"
    assert rebind_op["approach_id"] == OLD_ACCEPT_ID
    assert rebind_op["outcome"] == "failure"
    assert rebind_op["expected"]["from_node_id"] == SELECTED_SCENE_ID
    assert len(prop_existing["preview"]) == 1
    delta = prop_existing["preview"][0]
    assert delta["kind"] == "changed"
    assert delta["entity_id"] == "t1_accept_fail"
    assert delta["path"] == "adventure.transitions[id=t1_accept_fail]"
    assert delta["before"]["to_node_id"] == "scene_corvus_mirror"
    assert delta["after"]["to_node_id"] == "n2_end"
    assert delta["after"]["from_node_id"] == SELECTED_SCENE_ID
    assert delta["after"]["trigger"] == delta["before"]["trigger"]
    assert validate_adventure(prop_existing["candidate_document"]) == []

    res_ending = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Создай финал ending_broken_oath и перенаправь туда t1_accept_fail.",
        },
    )
    assert res_ending.status_code == 200, res_ending.text
    body_ending = res_ending.json()
    assert body_ending["status"] == "proposal_ready", body_ending
    cand_ending = body_ending["proposal"]["candidate_document"]
    assert validate_adventure(cand_ending) == []
    redirected_tr = next(tr for tr in cand_ending["adventure"]["transitions"] if tr["id"] == "t1_accept_fail")
    assert redirected_tr["from_node_id"] == SELECTED_SCENE_ID
    assert redirected_tr["trigger"] == {"kind": "approach", "approach_id": OLD_ACCEPT_ID, "outcome": "failure"}
    assert redirected_tr["to_node_id"] == "ending_broken_oath"
    assert any(n["id"] == "ending_broken_oath" for n in cand_ending["adventure"]["turns"][2]["nodes"])

    # Author manually changed t1_accept_fail -> n2_end? Use a different author target so redirect != noop.
    # Actually author adds a new ending and points t1_accept_fail there in editor_text.
    author_doc = copy.deepcopy(doc)
    author_doc["adventure"]["turns"][2]["nodes"].append({
        "id": "ending_author_custom",
        "kind": "ending",
        "title": "Авторский финал",
        "description": "Финал, выбранный автором вручную.",
    })
    for tr in author_doc["adventure"]["transitions"]:
        if tr["id"] == "t1_accept_fail":
            tr["to_node_id"] = "ending_author_custom"
    res_protected = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": rev},
            "node_id": SELECTED_SCENE_ID,
            "message": "Перенаправь t1_accept_fail.",
            "workspace": {"scope": "document", "editor_text": json.dumps(author_doc, ensure_ascii=False)},
        },
    )
    assert res_protected.status_code == 200, res_protected.text
    prot_body = res_protected.json()
    assert prot_body["status"] == "validation_failed"
    assert any(i["code"] == "author_change_protected" for i in prot_body["issues"])


@pytest.mark.parametrize(
    ("ops", "expected_code", "expected_node_id"),
    [
        (
            [{"kind": "redirect_transition", "transition_id": "t0", "to_node_id": "scene_corvus_mirror"}],
            "unsupported_transition_kind",
            "n0",
        ),
        (
            [{"kind": "redirect_transition", "transition_id": "t1_accept_fail", "to_node_id": "n3_end"}],
            "invalid_target",
            SELECTED_SCENE_ID,
        ),
        (
            [{"kind": "redirect_transition", "transition_id": "t1_accept_fail", "to_node_id": "no_such_node"}],
            "invalid_target",
            SELECTED_SCENE_ID,
        ),
        (
            [
                {"kind": "redirect_transition", "transition_id": "t1_accept_fail", "to_node_id": "n2_end"},
                {"kind": "redirect_transition", "transition_id": "t1_accept_fail", "to_node_id": "scene_corvus_mirror"},
            ],
            "duplicate_operation",
            SELECTED_SCENE_ID,
        ),
        (
            [
                {"kind": "redirect_transition", "transition_id": "t1_accept_fail", "to_node_id": "n2_end"},
                {"kind": "remove_transition", "transition_id": "t1_accept_fail"},
            ],
            "duplicate_operation",
            SELECTED_SCENE_ID,
        ),
        (
            [
                {"kind": "remove_transition", "transition_id": "t1_accept_fail"},
                {
                    "kind": "add_transition",
                    "from_node_id": SELECTED_SCENE_ID,
                    "approach_id": OLD_ACCEPT_ID,
                    "outcome": "failure",
                    "to_node_id": "n2_end",
                    "transition_id": "t1_accept_fail",
                },
            ],
            "duplicate_transition_id",
            SELECTED_SCENE_ID,
        ),
    ],
)
def test_redirect_transition_rejects_ready_invalid_target_duplicate_and_conflicts(
    client, admin, ops, expected_code, expected_node_id
):
    doc = corvus_document()
    plan = {"message": "Пробую перенаправить переход.", "operations": ops}
    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", plan)]},
        {"tool_calls": [("propose_adventure_edits", plan)]},
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Измени переход.",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "validation_failed"
    assert body["proposal"] is None
    assert any(i["code"] == expected_code and i.get("node_id") == expected_node_id for i in body["issues"])


def test_redirect_transition_preserves_full_validator(client, admin):
    doc = corvus_document()
    # Redirecting all incoming edges of scene_corvus_mirror to n2_end leaves scene_corvus_mirror unreachable.
    bad_plan = {
        "message": "Увожу все переходы от зеркальной сцены.",
        "operations": [
            {"kind": "redirect_transition", "transition_id": "t1_accept_fail", "to_node_id": "n2_end"},
            {"kind": "redirect_transition", "transition_id": "t1_probe_fail", "to_node_id": "n2_end"},
            {"kind": "redirect_transition", "transition_id": "t1_fb_fail", "to_node_id": "n2_end"},
            {"kind": "redirect_transition", "transition_id": "t1_unm", "to_node_id": "n2_end"},
        ],
    }
    llm = ScriptedLLM([
        {"tool_calls": [("propose_adventure_edits", bad_plan)]},
        {"tool_calls": [("propose_adventure_edits", bad_plan)]},
    ])
    client.app.state.studio_llm = llm

    res = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={"source": {"kind": "preview", "document": doc}, "node_id": SELECTED_SCENE_ID, "message": "Перенаправь."},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "validation_failed"
    assert any(i["code"] == "validation" for i in body["issues"])


def test_off_focus_invalid_outcome_retry_emits_per_failed_node_context_and_fallback(client, admin):
    doc = corvus_document()
    mirror = doc["adventure"]["turns"][2]["nodes"][1]
    assert mirror["id"] == "scene_corvus_mirror"
    # Mirror has npc_1 (in world) + npc_ghost (missing from world), and an automatic approach without check.
    mirror["npc_ids"] = ["npc_1", "npc_ghost"]
    mirror["approaches"].append({
        "id": "app_mirror_auto",
        "title": "Тихо уйти",
        "description": "Покинуть зал без проверки.",
        "location_ids": ["loc_a"],
        "requires": {"mode": "all", "predicates": []},
        "check": None,
        "on_success": [],
        "on_failure": [],
    })

    # Focus is n0 (opening), while error occurs on off-focus scene_corvus_mirror!
    llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Добавляю переход провала для автоматического способа.",
                        "operations": [
                            {
                                "kind": "add_transition",
                                "from_node_id": "scene_corvus_mirror",
                                "approach_id": "app_mirror_auto",
                                "outcome": "failure",
                                "to_node_id": "n3_end",
                            }
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Исправил исход на success.",
                        "operations": [
                            {
                                "kind": "add_transition",
                                "from_node_id": "scene_corvus_mirror",
                                "approach_id": "app_mirror_auto",
                                "outcome": "success",
                                "to_node_id": "n3_end",
                            }
                        ],
                    },
                )
            ]
        },
        # Second test call: location-absent error (empty message / unknown transition mentioning mirror ID in text)
        # must NOT derive node_id from message and must fall back to focus_node_id ("n0").
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Переход у scene_corvus_mirror не найден.",
                        "operations": [
                            {"kind": "remove_transition", "transition_id": "nonexistent_tr_for_scene_corvus_mirror"}
                        ],
                    },
                )
            ]
        },
        {
            "tool_calls": [
                (
                    "propose_adventure_edits",
                    {
                        "message": "Ничего не удаляю.",
                        "operations": [],
                    },
                )
            ]
        },
    ])
    client.app.state.studio_llm = llm

    res_off_focus = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": "n0",
            "message": "Свяжи новый способ в scene_corvus_mirror с финалом.",
        },
    )
    assert res_off_focus.status_code == 200, res_off_focus.text
    assert res_off_focus.json()["status"] == "proposal_ready"
    assert len(llm.requests) == 2

    retry_fb = json.loads(llm.requests[1]["messages"][1]["content"])["retry_feedback"]
    assert retry_fb["focus_node_id"] == "n0"
    assert retry_fb["errors"][0]["code"] == "invalid_outcome"
    assert retry_fb["errors"][0]["node_id"] == "scene_corvus_mirror"
    assert retry_fb["failed_node_ids"] == ["scene_corvus_mirror"]
    assert set(retry_fb["node_contexts"].keys()) == {"scene_corvus_mirror"}
    mirror_ctx = retry_fb["node_contexts"]["scene_corvus_mirror"]
    assert mirror_ctx["npc_ids"] == ["npc_1"]  # npc_ghost excluded because absent from world.npcs
    assert all(a["node_id"] == "scene_corvus_mirror" for a in mirror_ctx["allowed_actions"])
    auto_action = next(a for a in mirror_ctx["allowed_actions"] if a["approach_id"] == "app_mirror_auto")
    assert auto_action["outcomes"] == ["success"]
    assert [t["node_id"] for t in mirror_ctx["allowed_targets"]] == ["n3_end"]
    assert all(a["node_id"] == "scene_corvus_mirror" for a in retry_fb["allowed_actions"])

    res_fallback = client.post(
        PROPOSALS_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": "n0",
            "message": "Удали несуществующий переход.",
        },
    )
    assert res_fallback.status_code == 200, res_fallback.text
    assert res_fallback.json()["status"] == "answered"
    assert len(llm.requests) == 4
    fallback_fb = json.loads(llm.requests[3]["messages"][1]["content"])["retry_feedback"]
    assert "node_id" not in fallback_fb["errors"][0]
    assert fallback_fb["failed_node_ids"] == ["n0"]
    assert set(fallback_fb["node_contexts"].keys()) == {"n0"}
    assert fallback_fb["node_contexts"]["n0"]["npc_ids"] == ["npc_1"]
    assert fallback_fb["node_contexts"]["n0"]["allowed_targets"] == []


def test_proposal_prompt_documents_new_ops_and_unsupported_changes():
    from app.agents.adventure_proposal import ADVENTURE_PROPOSAL_PROMPT

    assert "append_npc_line" in ADVENTURE_PROPOSAL_PROMPT
    assert "redirect_transition" in ADVENTURE_PROPOSAL_PROMPT
    for keyword in ("check", "hook", "activation", "approach", "npc_ids", "operations: []"):
        assert keyword in ADVENTURE_PROPOSAL_PROMPT
