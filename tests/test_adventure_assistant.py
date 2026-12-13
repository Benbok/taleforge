import asyncio
import copy
import json
from uuid import uuid4

from sqlalchemy import func, select

from app.agents.llm import LLMError, ScriptedLLM
from app.db.models import AuthorProject, Campaign, ImportedAdventureDraftRevision, LlmCall
from tests.test_adventure_drafts import example_v2, second_admin, technical_v2_graph
from tests.test_api import invite, register

URL = "/api/author/adventure-assistant/messages"


def test_assistant_can_ground_first_npc_line_with_explicit_zero_index(client, admin):
    doc = technical_v2_graph()
    doc["adventure"]["turns"][1]["nodes"][0]["npc_lines"] = []
    client.app.state.studio_llm = ScriptedLLM([{"tool_calls": [("propose_node_edits", {
        "message": "Добавляю первую реплику.", "changes": [
            {"field": "npc_line", "npc_id": "npc_1", "line_index": 0, "after": "Вот условия договора."},
        ],
    })]}])
    res = client.post(URL, headers=admin, json={
        "source": {"kind": "preview", "document": doc}, "node_id": "n1", "message": "Добавь реплику.",
    })
    assert res.status_code == 200, res.text
    change = res.json()["proposal"]["changes"][0]
    assert change["line_index"] is None and change["before"] == ""


def test_assistant_can_propose_a_private_conditional_instruction(client, admin):
    doc = technical_v2_graph()
    doc["adventure"]["turns"][1]["nodes"][0]["author_notes"] = "Не раскрывать тайну заранее."
    notes = "Не раскрывать тайну заранее. Если спросят об условиях, связной объясняет договор."
    llm = ScriptedLLM([{"tool_calls": [("propose_node_edits", {
        "message": "Предлагаю указание мастеру.", "changes": [{"field": "author_notes", "after": notes}],
    })]}])
    client.app.state.studio_llm = llm
    res = client.post(URL, headers=admin, json={
        "source": {"kind": "preview", "document": doc}, "node_id": "n1", "message": "Объяснить, если спросят.",
    })
    assert res.status_code == 200, res.text
    change = res.json()["proposal"]["changes"][0]
    assert (change["field"], change["before"], change["after"]) == (
        "author_notes", "Не раскрывать тайну заранее.", notes,
    )
    assert json.loads(llm.requests[0]["messages"][1]["content"])["node"]["author_notes"] == change["before"]


def _failing_llm():
    class FailingLLM(ScriptedLLM):
        async def complete(self, messages, **kwargs):
            self.requests.append(list(messages))
            raise LLMError("provider down")

    return FailingLLM([])


def _count(client, model):
    async def go():
        async with client.app.state.sessionmaker() as s:
            return await s.scalar(select(func.count()).select_from(model))

    return asyncio.run(go())


def _llm_calls(client):
    async def go():
        async with client.app.state.sessionmaker() as s:
            return list(await s.scalars(select(LlmCall).order_by(LlmCall.created_at)))

    return asyncio.run(go())


def test_assistant_preview_source_does_not_create_campaign_or_revision(client, admin):
    doc = technical_v2_graph()
    campaigns_before = _count(client, Campaign)
    projects_before = _count(client, AuthorProject)
    revisions_before = _count(client, ImportedAdventureDraftRevision)

    reply_payload = {
        "message": "Усилил напряжение в описании сцены и обновил реплику связного.",
        "node_id": "n1",
        "changes": [
            {"field": "description", "after": "Холодный ветер бьёт в створки запертой двери."},
            {"field": "objective", "after": "Найти способ открыть дверь до смены караула."},
            {"field": "npc_line", "npc_id": "npc_1", "after": "Шевелись, патруль вернётся через минуту."},
        ],
    }
    llm = ScriptedLLM([{"tool_calls": [("propose_node_edits", reply_payload)]}])
    client.app.state.studio_llm = llm

    res = client.post(
        URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": "n1",
            "message": "Сделай описание острее и поправь реплику НПС-1.",
            "history": [{"role": "user", "content": "Сцена пока звучит сухо.", "node_id": "n1"}],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["node_id"] == "n1"
    assert body["base_revision"] == 0
    assert body["message"] == reply_payload["message"]
    assert body["proposal"] == {
        "node_id": "n1",
        "base_revision": 0,
        "changes": [
            {
                "field": "description",
                "npc_id": None,
                "npc_title": None,
                "line_index": None,
                "before": "Описание 1",
                "after": "Холодный ветер бьёт в створки запертой двери.",
            },
            {
                "field": "objective",
                "npc_id": None,
                "npc_title": None,
                "line_index": None,
                "before": "Проверить дверь",
                "after": "Найти способ открыть дверь до смены караула.",
            },
            {
                "field": "npc_line",
                "npc_id": "npc_1",
                "npc_title": "НПС-1",
                "line_index": 0,
                "before": "Реплика 1",
                "after": "Шевелись, патруль вернётся через минуту.",
            },
        ],
    }

    assert _count(client, Campaign) == campaigns_before
    assert _count(client, AuthorProject) == projects_before
    assert _count(client, ImportedAdventureDraftRevision) == revisions_before

    calls = _llm_calls(client)
    assert len(calls) == 1
    assert calls[0].purpose == "adventure_assistant"
    assert calls[0].campaign_id is None
    assert calls[0].error is None

    sent = json.loads(llm.requests[0]["messages"][1]["content"])
    assert sent["node"]["id"] == "n1"
    assert [loc["id"] for loc in sent["locations"]] == ["loc_a"]
    assert [npc["id"] for npc in sent["npcs"]] == ["npc_1"]
    assert len(sent["incoming_transitions"]) == 1
    assert len(sent["outgoing_transitions"]) == 5
    assert sent["history"] == [{"role": "user", "content": "Сцена пока звучит сухо.", "node_id": "n1"}]
    assert sent["author_message"] == "Сделай описание острее и поправь реплику НПС-1."


def test_assistant_draft_and_project_sources_and_unsaved_snapshot(client, admin):
    doc = technical_v2_graph()
    draft_id = str(uuid4())
    saved_draft = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=admin,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved_draft.status_code == 200

    # Draft source with unsaved browser document edit computes "before" from the supplied snapshot.
    unsaved_doc = copy.deepcopy(doc)
    unsaved_doc["adventure"]["turns"][1]["nodes"][0]["title"] = "Черновой заголовок"
    client.app.state.studio_llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Предлагаю более точный заголовок.",
                        "changes": [{"field": "title", "after": "Запертый шлюз"}],
                    },
                )
            ]
        }
    ])
    draft_res = client.post(
        URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": 1, "document": unsaved_doc},
            "node_id": "n1",
            "message": "Улучши заголовок.",
        },
    )
    assert draft_res.status_code == 200, draft_res.text
    assert draft_res.json()["proposal"]["base_revision"] == 1
    assert draft_res.json()["proposal"]["changes"][0]["before"] == "Черновой заголовок"
    assert draft_res.json()["proposal"]["changes"][0]["after"] == "Запертый шлюз"
    assert _count(client, ImportedAdventureDraftRevision) == 1

    # Promote to project and query via project source (without passing document copy).
    promoted = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=admin,
        json={"expected_revision": 1},
    )
    assert promoted.status_code == 200
    project_id = promoted.json()["project_id"]

    client.app.state.studio_llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Можно уточнить описание финала.",
                        "changes": [{"field": "description", "after": "Победный исход спасёт отряд."}],
                    },
                )
            ]
        }
    ])
    proj_res = client.post(
        URL,
        headers=admin,
        json={
            "source": {"kind": "project", "project_id": project_id, "base_revision": 1},
            "node_id": "n2_end",
            "message": "Доработай финал.",
        },
    )
    assert proj_res.status_code == 200, proj_res.text
    assert proj_res.json()["proposal"]["base_revision"] == 1
    assert proj_res.json()["proposal"]["changes"][0]["before"] == "Конец 2"
    assert _count(client, ImportedAdventureDraftRevision) == 1

    calls = _llm_calls(client)
    assert calls[-2].campaign_id is None
    assert calls[-1].campaign_id is not None


def test_assistant_access_control_and_stale_revision(client, admin, root):
    doc = technical_v2_graph()
    draft_id = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=admin,
        json={"expected_revision": 0, "document": doc},
    ).status_code == 200

    doc_v2 = copy.deepcopy(doc)
    doc_v2["adventure"]["turns"][1]["nodes"][0]["title"] = "Сцена 1 (ред. 2)"
    assert client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=admin,
        json={"expected_revision": 1, "document": doc_v2},
    ).status_code == 200

    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm

    # Another admin cannot read someone else's draft.
    other = second_admin(client, root)
    assert (
        client.post(
            URL,
            headers=other,
            json={"source": {"kind": "draft", "draft_id": draft_id, "base_revision": 2}, "node_id": "n1", "message": "Привет"},
        ).status_code
        == 404
    )

    # Stale revision on draft -> 409 without calling LLM.
    stale_draft = client.post(
        URL,
        headers=admin,
        json={"source": {"kind": "draft", "draft_id": draft_id, "base_revision": 1}, "node_id": "n1", "message": "Привет"},
    )
    assert stale_draft.status_code == 409
    assert stale_draft.json()["detail"]["current_revision"] == 2

    # Promote draft, save revision 3 on project, then test foreign access, non-admin access, and stale revision.
    project_id = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=admin,
        json={"expected_revision": 2},
    ).json()["project_id"]

    # Non-admin player is forbidden.
    game = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        headers=admin,
        json={"request_key": f"req-{uuid4()}", "players": 2},
    )
    assert game.status_code == 201, game.text
    player = register(client, invite(client, admin, game.json()["campaign_id"])["token"], "player-1")
    assert (
        client.post(
            URL,
            headers=player,
            json={"source": {"kind": "preview", "document": doc}, "node_id": "n1", "message": "Привет"},
        ).status_code
        == 403
    )

    doc_v3 = copy.deepcopy(doc_v2)
    doc_v3["adventure"]["turns"][1]["nodes"][0]["title"] = "Сцена 1 (ред. 3)"
    assert client.put(
        f"/api/author/projects/{project_id}/adventure-document",
        headers=admin,
        json={"expected_revision": 2, "document": doc_v3},
    ).status_code == 200

    assert (
        client.post(
            URL,
            headers=other,
            json={"source": {"kind": "project", "project_id": project_id, "base_revision": 3}, "node_id": "n1", "message": "Привет"},
        ).status_code
        == 404
    )
    stale_proj = client.post(
        URL,
        headers=admin,
        json={"source": {"kind": "project", "project_id": project_id, "base_revision": 2}, "node_id": "n1", "message": "Привет"},
    )
    assert stale_proj.status_code == 409
    assert stale_proj.json()["detail"]["current_revision"] == 3
    assert llm.requests == []


def test_assistant_rejects_out_of_scope_model_output(client, admin):
    doc = technical_v2_graph()
    # Add an extra world NPC who is NOT part of node n1.
    doc["world"]["npcs"].append({
        "id": "npc_outsider",
        "title": "Посторонний",
        "description": "Не в этой сцене",
        "location_id": "loc_a",
        "role": "Житель",
        "motives": [],
        "attitude": 0,
        "known_fact_ids": [],
    })

    bad_replies = [
        # 1. Targets another node_id
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Поправил соседний узел.",
                        "node_id": "n2_end",
                        "changes": [{"field": "title", "after": "Другой узел"}],
                    },
                )
            ]
        },
        # 2. Targets NPC not in selected node's npc_ids
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Добавил реплику.",
                        "changes": [{"field": "npc_line", "npc_id": "npc_outsider", "after": "Лишняя реплика"}],
                    },
                )
            ]
        },
        # 3. Disallowed field on ending node (objective)
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Добавил задачу финалу.",
                        "changes": [{"field": "objective", "after": "Нельзя"}],
                    },
                )
            ]
        },
        # 4. Forbidden structural field (transitions)
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Поменял переходы.",
                        "changes": [{"field": "transitions", "after": "hacked"}],
                    },
                )
            ]
        },
    ]

    for idx, reply in enumerate(bad_replies):
        client.app.state.studio_llm = ScriptedLLM([reply])
        target_node = "n2_end" if idx == 2 else "n1"
        res = client.post(
            URL,
            headers=admin,
            json={"source": {"kind": "preview", "document": doc}, "node_id": target_node, "message": "Исправь"},
        )
        assert res.status_code == 409, res.text

    assert _count(client, ImportedAdventureDraftRevision) == 0
    calls = _llm_calls(client)
    assert len(calls) == 4
    assert all(call.error == "invalid_reply" for call in calls)


def test_assistant_provider_error_allows_retry_without_mutation(client, admin):
    doc = technical_v2_graph()
    client.app.state.studio_llm = _failing_llm()
    payload = {"source": {"kind": "preview", "document": doc}, "node_id": "n1", "message": "Подскажи правку"}

    failed = client.post(URL, headers=admin, json=payload)
    assert failed.status_code == 409
    assert _count(client, ImportedAdventureDraftRevision) == 0

    calls = _llm_calls(client)
    assert len(calls) == 1
    assert calls[0].error == "provider_error"

    client.app.state.studio_llm = ScriptedLLM([
        {
            "tool_calls": [
                (
                    "propose_node_edits",
                    {
                        "message": "Вот вариант задачи без изменения других полей.",
                        "changes": [{"field": "objective", "after": "Вскрыть замок до смены караула"}],
                    },
                )
            ]
        }
    ])
    retried = client.post(URL, headers=admin, json=payload)
    assert retried.status_code == 200, retried.text
    assert retried.json()["proposal"]["changes"][0]["after"] == "Вскрыть замок до смены караула"
    assert _count(client, ImportedAdventureDraftRevision) == 0
