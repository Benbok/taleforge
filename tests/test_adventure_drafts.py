import json
from pathlib import Path
from uuid import uuid4

from tests.conftest import login


def second_admin(client, root):
    r = client.post("/api/admin/users", json={"name": "Other", "password": "secret1"}, headers=root)
    assert r.status_code == 201, r.text
    return login(client, "Other", "secret1")


def example_v2():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v2.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def technical_v2_graph():
    return {
        "schema_version": 2,
        "world": {
            "title": "Технический полигон",
            "description": "Компактный граф для проверки правил v2.",
            "rules": [],
            "locations": [{"id": "loc_a", "title": "Узел А", "description": "Первая точка.", "features": []}],
            "passages": [],
            "factions": [],
            "npcs": [{
                "id": "npc_1", "title": "НПС-1", "description": "Свидетель",
                "location_id": "loc_a", "role": "Связной", "motives": [], "attitude": 0, "known_fact_ids": [],
            }],
            "objects": [],
            "items": [{"id": "item_1", "title": "Жетон", "description": "Пропуск", "location_id": "loc_a", "hidden": False}],
        },
        "adventure": {
            "title": "Технический сценарий",
            "premise": "Проверка переходов, повторов и веток.",
            "hero_requirements": [],
            "pregenerated_heroes": [],
            "main_quest_id": "q_main",
            "quests": [{"id": "q_main", "title": "Квест", "description": "Дойти до финала.", "task_ids": ["t_1"]}],
            "tasks": [{
                "id": "t_1", "title": "Задача", "description": "Открыть путь.", "stakes": "Время.",
                "completion": {"mode": "all", "predicates": [{"kind": "party_has_item", "target_id": "item_1"}]},
                "routes": [{"id": "r_1", "title": "Маршрут", "description": "Через сцену.", "steps": [{"node_id": "n1", "approach_id": "ap_check"}]}],
            }],
            "facts": [{"id": "f_1", "title": "Факт", "description": "Секрет", "visibility": "author"}],
            "clues": [{"id": "c_1", "title": "Улика", "description": "Зацепка", "fact_id": "f_1", "sources": [{"node_id": "n1", "approach_id": "ap_check"}]}],
            "initial_state": {"node_id": "n0", "location_id": "loc_a", "existing_fact_ids": ["f_1"], "revealed_clue_ids": [], "party_item_ids": []},
            "branches": [
                {"id": "br_a", "title": "Ветка А"},
                {"id": "br_b", "title": "Ветка Б"},
            ],
            "turns": [
                {"number": 0, "nodes": [{
                    "id": "n0", "kind": "opening", "title": "Старт", "description": "Завязка",
                    "hook": "Повод", "team_prompt": "Назовите отряд", "guide_npc_id": "npc_1",
                    "shared": True, "location_ids": ["loc_a"], "npc_ids": ["npc_1"],
                    "npc_lines": [{"npc_id": "npc_1", "text": "Начинайте."}],
                }]},
                {"number": 1, "nodes": [{
                    "id": "n1", "kind": "scene", "title": "Сцена 1", "description": "Описание 1",
                    "branch_id": "br_a", "location_ids": ["loc_a"], "npc_ids": ["npc_1"],
                    "npc_lines": [{"npc_id": "npc_1", "text": "Реплика 1"}],
                    "clue_ids": ["c_1"], "object_ids": [], "objective": "Проверить дверь",
                    "approaches": [{
                        "id": "ap_check", "title": "Проверка", "description": "Бросок",
                        "location_ids": ["loc_a"], "requires": {"mode": "all", "predicates": []},
                        "check": {"trait": "int", "difficulty": 11},
                        "on_success": [{"kind": "reveal_clue", "target_id": "c_1"}, {"kind": "give_item", "target_id": "item_1"}],
                        "on_failure": [{"kind": "change_npc_attitude", "target_id": "npc_1", "delta": -1}],
                    }],
                    "fallback": {
                        "description": "Импровизация", "check": {"trait": "dex", "difficulty": 13},
                        "on_success": [{"kind": "give_item", "target_id": "item_1"}], "on_failure": [],
                    },
                    "unmatched": {"description": "Не подходит", "on_failure": []},
                }]},
                {"number": 2, "nodes": [
                    {"id": "n2_end", "kind": "ending", "title": "Быстрый финал", "description": "Конец 2", "branch_id": "br_a"},
                    {
                        "id": "n2_retry", "kind": "scene", "title": "Сцена 2 (ветка Б)", "description": "Повтор",
                        "branch_id": "br_b", "location_ids": ["loc_a"], "npc_ids": ["npc_1"],
                        "npc_lines": [], "clue_ids": [], "object_ids": [], "objective": "Повторить",
                        "approaches": [{
                            "id": "ap_retry", "title": "Повтор", "description": "Сложнее",
                            "location_ids": ["loc_a"], "requires": {"mode": "all", "predicates": []},
                            "check": {"trait": "int", "difficulty": 14},
                            "retry_of": {"node_id": "n1", "approach_id": "ap_check"},
                            "on_success": [{"kind": "give_item", "target_id": "item_1"}], "on_failure": [],
                        }],
                        "unmatched": {"description": "Провал", "on_failure": []},
                    },
                ]},
                {"number": 3, "nodes": [{"id": "n3_end", "kind": "ending", "title": "Поздний финал", "description": "Конец 3", "branch_id": "br_b"}]},
            ],
            "transitions": [
                {"id": "t0", "from_node_id": "n0", "to_node_id": "n1", "trigger": {"kind": "ready"}},
                {"id": "t1_ok", "from_node_id": "n1", "to_node_id": "n2_end", "trigger": {"kind": "approach", "approach_id": "ap_check", "outcome": "success"}},
                {"id": "t1_fail", "from_node_id": "n1", "to_node_id": "n2_retry", "trigger": {"kind": "approach", "approach_id": "ap_check", "outcome": "failure"}},
                {"id": "t1_fb_ok", "from_node_id": "n1", "to_node_id": "n2_end", "trigger": {"kind": "approach", "approach_id": "$improvised", "outcome": "success"}},
                {"id": "t1_fb_fail", "from_node_id": "n1", "to_node_id": "n2_retry", "trigger": {"kind": "approach", "approach_id": "$improvised", "outcome": "failure"}},
                {"id": "t1_unm", "from_node_id": "n1", "to_node_id": "n2_retry", "trigger": {"kind": "approach", "approach_id": "$unmatched", "outcome": "failure"}},
                {"id": "t2_ok", "from_node_id": "n2_retry", "to_node_id": "n3_end", "trigger": {"kind": "approach", "approach_id": "ap_retry", "outcome": "success"}},
                {"id": "t2_fail", "from_node_id": "n2_retry", "to_node_id": "n3_end", "trigger": {"kind": "approach", "approach_id": "ap_retry", "outcome": "failure"}},
                {"id": "t2_unm", "from_node_id": "n2_retry", "to_node_id": "n3_end", "trigger": {"kind": "approach", "approach_id": "$unmatched", "outcome": "failure"}},
            ],
        },
    }


def test_draft_revisions_access_and_retries(client, admin, root):
    url = "/api/author/adventure-drafts"
    draft_id = str(uuid4())
    detail = f"{url}/{draft_id}"
    document = example_v2()
    payload = {"expected_revision": 0, "document": document}
    created = client.put(detail, json=payload, headers=admin)
    assert created.status_code == 200, created.text
    assert created.json()["revision"] == 1
    assert client.put(detail, json=payload, headers=admin).json() == created.json()

    document["adventure"]["title"] = "Исправленный колокол"
    changed = client.put(detail, json={"expected_revision": 1, "document": document}, headers=admin)
    assert changed.status_code == 200, changed.text
    assert changed.json()["revision"] == 2
    assert client.put(detail, json=payload, headers=admin).status_code == 409
    assert client.get(detail, headers=admin).json() == changed.json()
    assert client.get(url, headers=admin).json() == [
        {"id": draft_id, "revision": 2, "title": "Исправленный колокол"},
    ]

    other = second_admin(client, root)
    assert client.get(url, headers=other).json() == []
    assert client.get(detail, headers=other).status_code == 404
    assert client.put(detail, json={"expected_revision": 2, "document": document}, headers=other).status_code == 404


def test_broken_references_fail_before_saving(client, admin):
    draft_id = str(uuid4())
    url = f"/api/author/adventure-drafts/{draft_id}"
    document = technical_v2_graph()
    document["adventure"]["tasks"][0]["routes"][0]["steps"][0]["approach_id"] = "missing"
    response = client.put(url, json={"expected_revision": 0, "document": document}, headers=admin)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["issues"][0]["path"] == "adventure.tasks[0].routes[0].steps[0].approach_id"
    assert client.get(url, headers=admin).status_code == 404


def test_clues_on_exclusive_outcomes_do_not_unlock_earlier_actions():
    from app.core.authoring.adventure_document import validate_adventure

    document = example_v2()
    adventure = document["adventure"]
    node = adventure["turns"][1]["nodes"][0]
    first = adventure["clues"][0]
    second = {
        **first, "id": "second_clue",
        "sources": [{"node_id": node["id"], "approach_id": "convince_kornel"}],
    }
    adventure["clues"].append(second)
    persuade = node["approaches"][0]
    condition = {"kind": "clue_revealed", "target_id": first["id"]}
    effect = {"kind": "reveal_clue", "target_id": second["id"]}
    persuade["requires"]["predicates"].append(condition)
    persuade["on_success"].append(effect)
    assert [issue["path"] for issue in validate_adventure(document)] == ["adventure.clues[1].sources"]

    persuade["on_success"].remove(effect)
    persuade["requires"]["predicates"].remove(condition)
    archive = next(node for node in adventure["turns"][2]["nodes"] if node["id"] == "n2_archive_detour")
    later = archive["approaches"][0]
    later["requires"]["predicates"].append(condition)
    later["on_success"].append(effect)
    second["sources"] = [{"node_id": archive["id"], "approach_id": later["id"]}]
    assert not validate_adventure(document)


def test_only_v2_accepted_on_draft_promote_project_and_launch(client, admin):
    assert client.post("/api/campaigns", json={"name": "Legacy"}, headers=admin).status_code == 405
    assert client.post("/api/author/projects", json={"title": "Legacy"}, headers=admin).status_code == 405
    assert client.get("/api/modules", headers=admin).status_code == 404

    import asyncio
    from app.core.authoring.contracts import AuthorProjectCreate
    from app.core.authoring.projects import create_project
    from app.db.models import ImportedAdventureDraftRevision, User

    v1_doc = {**example_v2(), "schema_version": 1}
    draft_id = str(uuid4())
    res_put = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": v1_doc},
        headers=admin,
    )
    assert res_put.status_code == 422
    assert res_put.json()["detail"]["issues"][0]["path"] == "schema_version"

    # Seed an older v1 draft and v1 project directly in DB to verify promote, update, and launch reject it.
    v1_draft_id = str(uuid4())
    v1_proj_draft_id = str(uuid4())

    async def seed_v1():
        async with client.app.state.sessionmaker() as s:
            from sqlalchemy import select
            owner = await s.scalar(select(User).where(User.name == "Arty"))
            assert owner is not None
            s.add(ImportedAdventureDraftRevision(
                draft_id=v1_draft_id, revision=1, owner_id=owner.id, title="Legacy V1", document=v1_doc,
            ))
            s.add(ImportedAdventureDraftRevision(
                draft_id=v1_proj_draft_id, revision=1, owner_id=owner.id, title="Legacy V1 Project", document=v1_doc,
            ))
            await s.flush()
            proj = await create_project(s, owner, AuthorProjectCreate(title="Legacy V1 Project"))
            proj.imported_draft_id = v1_proj_draft_id
            proj.imported_draft_revision = 1
            await s.commit()
            return proj.id

    v1_project_id = asyncio.run(seed_v1())

    # Legacy v1 draft and v1 project are excluded from v2 listings.
    assert client.get("/api/author/adventure-drafts", headers=admin).json() == []
    assert client.get("/api/author/projects", headers=admin).json() == []
    assert client.get("/api/adventures/catalog", headers=admin).json() == []

    promote_v1 = client.post(
        f"/api/author/adventure-drafts/{v1_draft_id}/project",
        json={"expected_revision": 1},
        headers=admin,
    )
    assert promote_v1.status_code == 422
    assert promote_v1.json()["detail"]["issues"][0]["path"] == "schema_version"

    launch_v1 = client.post(
        f"/api/author/projects/{v1_project_id}/scenario-games",
        json={"request_key": f"v1-{uuid4()}", "players": 1},
        headers=admin,
    )
    assert launch_v1.status_code == 422
    assert launch_v1.json()["detail"]["issues"][0]["path"] == "schema_version"

    # Existing v2 project rejects saving a v1 overwrite.
    v2_draft = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{v2_draft}",
        json={"expected_revision": 0, "document": technical_v2_graph()},
        headers=admin,
    ).status_code == 200
    v2_pid = client.post(
        f"/api/author/adventure-drafts/{v2_draft}/project",
        json={"expected_revision": 1},
        headers=admin,
    ).json()["project_id"]
    bad_save = client.put(
        f"/api/author/projects/{v2_pid}/adventure-document",
        json={"expected_revision": 1, "document": v1_doc},
        headers=admin,
    )
    assert bad_save.status_code == 422
    assert bad_save.json()["detail"]["issues"][0]["path"] == "schema_version"


def test_promote_current_revision_creates_one_private_project(client, admin, root):
    document = example_v2()
    draft_url = f"/api/author/adventure-drafts/{uuid4()}"
    put = client.put(draft_url, json={"expected_revision": 0, "document": document}, headers=admin)
    assert put.status_code == 200
    document["adventure"]["title"] = "Последняя версия колокола"
    assert client.put(draft_url, json={"expected_revision": 1, "document": document}, headers=admin).status_code == 200

    other = second_admin(client, root)
    promote = f"{draft_url}/project"
    assert client.post(promote, json={"expected_revision": 2}, headers=other).status_code == 404
    assert client.post(promote, json={"expected_revision": 1}, headers=admin).status_code == 409
    promoted = client.post(promote, json={"expected_revision": 2}, headers=admin)
    assert promoted.status_code == 200, promoted.text
    project_id = promoted.json()["project_id"]
    assert client.post(promote, json={"expected_revision": 2}, headers=admin).json() == promoted.json()

    assert client.get("/api/author/adventure-drafts", headers=admin).json() == []
    projects = client.get("/api/author/projects", headers=admin).json()
    assert [(project["id"], project["title"], project["listed"]) for project in projects] == [
        (project_id, document["adventure"]["title"], True),
    ]
    project_url = f"/api/author/projects/{project_id}"
    assert client.get(project_url, headers=admin).json()["project"]["imported_adventure"] is True
    assert client.get(f"{project_url}/adventure-document", headers=admin).json()["document"] == document
    assert client.get(f"{project_url}/adventure-document", headers=other).status_code == 404
    assert client.post(f"{project_url}/publish", json={"expected_revision": 1, "request_key": "publish"},
                       headers=admin).status_code in (404, 405)
    assert client.put(draft_url, json={"expected_revision": 2, "document": document}, headers=admin).status_code == 409

    # Promoted imported project appears in Worlds catalog ("Миры") with public summary only and can be toggled.
    catalog_res = client.get("/api/adventures/catalog", headers=other)
    assert catalog_res.status_code == 200
    assert len(catalog_res.json()) == 1
    entry = catalog_res.json()[0]
    assert entry["project_id"] == project_id
    assert entry["title"] == document["adventure"]["title"]
    assert entry["imported_adventure"] is True
    assert "author_notes" not in catalog_res.text

    assert client.put(f"{project_url}/catalog", json={"listed": False}, headers=admin).status_code == 200
    assert client.get("/api/adventures/catalog", headers=other).json() == []
    assert client.put(f"{project_url}/catalog", json={"listed": True}, headers=admin).status_code == 200
    assert len(client.get("/api/adventures/catalog", headers=other).json()) == 1


def test_v2_original_and_technical_graphs_validate_and_reject_graph_errors(client, admin):
    import copy
    from app.core.authoring.adventure_document import validate_adventure

    assert validate_adventure(example_v2()) == []
    assert validate_adventure(technical_v2_graph()) == []

    # Save technical v2 graph via API
    draft_id = str(uuid4())
    url = f"/api/author/adventure-drafts/{draft_id}"
    ok = client.put(url, json={"expected_revision": 0, "document": technical_v2_graph()}, headers=admin)
    assert ok.status_code == 200, ok.text

    # 1. Duplicate transition trigger
    dup = copy.deepcopy(technical_v2_graph())
    dup["adventure"]["transitions"].append({
        "id": "t_dup", "from_node_id": "n1", "to_node_id": "n2_end",
        "trigger": {"kind": "approach", "approach_id": "ap_check", "outcome": "success"},
    })
    assert any("Дублирующаяся" in i["message"] or "n1" in i["message"] for i in validate_adventure(dup))

    # 2. Skipped turn number
    skipped = copy.deepcopy(technical_v2_graph())
    skipped["adventure"]["turns"][2]["number"] = 3
    skipped["adventure"]["turns"][3]["number"] = 4
    assert any("adventure.turns[2].number" == i["path"] for i in validate_adventure(skipped))

    # 3. Dangling arrow (to missing node or across turns)
    dangling = copy.deepcopy(technical_v2_graph())
    dangling["adventure"]["transitions"][0]["to_node_id"] = "missing_node"
    assert any("adventure.transitions[0].to_node_id" == i["path"] for i in validate_adventure(dangling))

    across = copy.deepcopy(technical_v2_graph())
    across["adventure"]["transitions"][0]["to_node_id"] = "n2_end"
    assert any("adventure.transitions[0].to_node_id" == i["path"] for i in validate_adventure(across))

    # 4. Missing outcome transition
    missing_out = copy.deepcopy(technical_v2_graph())
    missing_out["adventure"]["transitions"] = [
        t for t in missing_out["adventure"]["transitions"] if t["id"] != "t1_fail"
    ]
    issues = validate_adventure(missing_out)
    assert any("n1" in i["message"] and "failure" in i["message"] for i in issues)

    # 5. Retry difficulty must strictly increase
    bad_retry = copy.deepcopy(technical_v2_graph())
    bad_retry["adventure"]["turns"][2]["nodes"][1]["approaches"][0]["check"]["difficulty"] = 11
    issues = validate_adventure(bad_retry)
    assert any("difficulty" in i["path"] and "n2_retry" in i["message"] for i in issues)

    # 6. Ending cannot have outgoing transitions
    from_ending = copy.deepcopy(technical_v2_graph())
    from_ending["adventure"]["transitions"].append({
        "id": "t_from_end", "from_node_id": "n2_end", "to_node_id": "n3_end",
        "trigger": {"kind": "ready"},
    })
    assert any("n2_end" in i["message"] for i in validate_adventure(from_ending))


def test_v2_project_revision_save_conflict_and_pinned_session(client, admin):
    import copy

    doc = technical_v2_graph()
    draft_id = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": doc},
        headers=admin,
    ).status_code == 200
    proj = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        json={"expected_revision": 1},
        headers=admin,
    )
    assert proj.status_code == 200, proj.text
    project_id = proj.json()["project_id"]

    # Launch a scenario game pinned to revision 1
    launched = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={"request_key": f"pin-{uuid4()}", "players": 1},
        headers=admin,
    )
    assert launched.status_code == 201, launched.text
    assert launched.json()["draft_revision"] == 1

    # Edit objective and transition target in project -> save revision 2
    edited = copy.deepcopy(doc)
    edited["adventure"]["turns"][1]["nodes"][0]["objective"] = "Обновлённая цель сцены 1"
    edited["adventure"]["transitions"][1]["to_node_id"] = "n2_retry"
    saved = client.put(
        f"/api/author/projects/{project_id}/adventure-document",
        json={"expected_revision": 1, "document": edited},
        headers=admin,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 2
    assert client.get(f"/api/author/projects/{project_id}/adventure-document", headers=admin).json()["document"] == edited

    # Second tab saving with stale expected_revision=1 gets 409 and sees current_revision=2
    stale = copy.deepcopy(edited)
    stale["adventure"]["turns"][1]["nodes"][0]["objective"] = "Правка из второй вкладки"
    conflict = client.put(
        f"/api/author/projects/{project_id}/adventure-document",
        json={"expected_revision": 1, "document": stale},
        headers=admin,
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["current_revision"] == 2

    # Pinned session still reads revision 1
    cid = launched.json()["campaign_id"]
    camp = client.get(f"/api/campaigns/{cid}", headers=admin).json()
    assert camp["scenario"]["draft_revision"] == 1


def test_project_revision_saves_new_branch_and_destination_together(client, admin):
    draft_url = f"/api/author/adventure-drafts/{uuid4()}"
    document = technical_v2_graph()
    initial = client.put(draft_url, json={"expected_revision": 0, "document": document}, headers=admin)
    assert initial.status_code == 200, initial.text
    project = client.post(f"{draft_url}/project", json={"expected_revision": 1}, headers=admin)
    assert project.status_code == 200, project.text
    url = f"/api/author/projects/{project.json()['project_id']}/adventure-document"

    graph = document["adventure"]
    graph["branches"].append({"id": "br_new", "title": "Обходная ветка"})
    graph["turns"][1]["nodes"][0]["approaches"].append({
        "id": "ap_new", "title": "Обход", "description": "Идти в обход", "location_ids": ["loc_a"],
        "requires": {"mode": "all", "predicates": []}, "check": None, "on_success": [], "on_failure": [],
    })
    graph["transitions"].append({
        "id": "tr_new", "from_node_id": "n1", "to_node_id": "n2_new",
        "trigger": {"kind": "approach", "approach_id": "ap_new", "outcome": "success"},
    })
    payload = {"expected_revision": 1, "document": document}
    assert client.put(url, json=payload, headers=admin).status_code == 422
    assert client.get(url, headers=admin).json()["revision"] == 1

    graph["turns"][2]["nodes"].append({
        "id": "n2_new", "kind": "ending", "title": "Финал обхода", "description": "Другой финал", "branch_id": "br_new",
    })
    saved = client.put(url, json=payload, headers=admin)
    assert saved.status_code == 200, saved.text
    reopened = client.get(url, headers=admin).json()
    assert reopened["revision"] == 2
    assert reopened["document"] == document
