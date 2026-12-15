from uuid import uuid4

from app.agents.llm import ScriptedLLM
from app.rules.dice import FixedDice
from tests.test_adventure_drafts import second_admin, technical_v2_graph


def test_playtest_runs_unsaved_node_without_changing_project(client, admin, root):
    document = technical_v2_graph()
    draft_url = f"/api/author/adventure-drafts/{uuid4()}"
    assert client.put(draft_url, json={"expected_revision": 0, "document": document}, headers=admin).is_success
    project = client.post(f"{draft_url}/project", json={"expected_revision": 1}, headers=admin)
    assert project.is_success, project.text
    project_url = f"/api/author/projects/{project.json()['project_id']}"
    url = f"{project_url}/node-playtests"
    graph = document["adventure"]
    scene = graph["turns"][1]["nodes"][0]
    scene["description"] = "Несохранённое описание для мастера."
    scene["approaches"].append({
        "id": "ap_new", "title": "Обход", "description": "Идти в обход", "location_ids": ["loc_a"],
        "requires": {"mode": "all", "predicates": []}, "check": None, "on_success": [], "on_failure": [],
    })
    graph["turns"][2]["nodes"].append({
        "id": "n2_new", "kind": "ending", "title": "Новый финал", "description": "Финал обхода", "branch_id": "br_a",
    })
    graph["transitions"].append({
        "id": "tr_new", "from_node_id": "n1", "to_node_id": "n2_new",
        "trigger": {"kind": "approach", "approach_id": "ap_new", "outcome": "success"},
    })
    llm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "clarification", "action_summary": "Осмотреться",
        })]},
        {"tool_calls": [("submit_scenario_clarification_v2", {"text": "Виден обходной путь."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_summary": "Обход", "approach_id": "ap_new", "action_quote": "Иду в обход",
        })]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Вы прошли в обход."})]},
    ])
    client.app.state.hero_llm = llm
    invalid = client.post(url, json={"document": document, "node_id": "does_not_exist"}, headers=admin)
    assert invalid.status_code == 422
    start = client.post(url, json={"document": document, "node_id": "n1"}, headers=admin)
    assert start.status_code == 201, start.text
    first = start.json()
    assert first["node_id"] == "n1" and first["step"] == 0
    assert any("Несохранённое описание" in b["text"] for b in first["blocks"])
    turns = f"{url}/{first['id']}/turns"
    other = second_admin(client, root)
    assert client.post(turns, json={"text": "Осматриваюсь", "step": 0}, headers=other).status_code == 404
    clarify = client.post(turns, json={"text": "Осматриваюсь", "step": 0}, headers=admin)
    assert clarify.status_code == 200, clarify.text
    clarification = clarify.json()
    assert clarification["node_id"] == "n1" and clarification["step"] == 1
    assert clarification["blocks"][0]["text"] == "Виден обходной путь."
    assert clarification["transition"] is None and clarification["roll"] is None
    assert client.post(turns, json={"text": "Осматриваюсь", "step": 0}, headers=admin).json() == clarification
    assert client.post(turns, json={"text": "Иду в обход", "step": 0}, headers=admin).status_code == 409
    result = client.post(turns, json={"text": "Иду в обход", "step": 1}, headers=admin)
    assert result.status_code == 200, result.text
    ending = result.json()
    assert ending["node_id"] == "n2_new" and ending["finished"]
    assert ending["transition"]["id"] == "tr_new"
    assert ending["blocks"][0]["text"] == "Вы прошли в обход."
    assert client.post(turns, json={"text": "Дальше", "step": 2}, headers=admin).status_code == 409
    saved = client.get(f"{project_url}/adventure-document", headers=admin).json()
    assert saved["revision"] == 1 and saved["document"] == technical_v2_graph()


def test_playtest_opening_and_failed_check_use_authored_edges(client, admin):
    document = technical_v2_graph()
    draft = f"/api/author/adventure-drafts/{uuid4()}"
    assert client.put(draft, json={"expected_revision": 0, "document": document}, headers=admin).is_success
    project = client.post(f"{draft}/project", json={"expected_revision": 1}, headers=admin)
    url = f"/api/author/projects/{project.json()['project_id']}/node-playtests"
    client.app.state.hero_llm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд начинает путь."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_summary": "Проверка", "approach_id": "ap_check", "action_quote": "Проверяю дверь",
        })]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Дверь не поддалась."})]},
    ])
    client.app.state.dice_factory = lambda: FixedDice([3])
    started = client.post(url, json={"document": document, "node_id": "n0"}, headers=admin)
    assert started.status_code == 201, started.text
    turns = f"{url}/{started.json()['id']}/turns"
    intro = client.post(turns, json={"text": "Искатели", "step": 0}, headers=admin)
    assert intro.status_code == 200, intro.text
    assert intro.json()["node_id"] == "n1" and intro.json()["transition"]["id"] == "t0"
    result = client.post(turns, json={"text": "Проверяю дверь", "step": 1}, headers=admin)
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["decision"] == "check"
    assert view["node_id"] == "n2_retry" and view["transition"]["id"] == "t1_fail"
    assert view["roll"]["natural"] == 3 and view["roll"]["difficulty"] == 11 and not view["roll"]["success"]
