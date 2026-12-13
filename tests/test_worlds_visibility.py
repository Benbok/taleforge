from uuid import uuid4

import pytest

from tests.test_adventure_drafts import technical_v2_graph

BASE = "/api/author/projects"
CATALOG = "/api/adventures/catalog"


@pytest.fixture
def world(client, root):
    draft_id = str(uuid4())
    doc = technical_v2_graph()
    saved = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=root,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved.status_code == 200, saved.text
    promoted = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=root,
        json={"expected_revision": saved.json()["revision"]},
    )
    assert promoted.status_code == 200, promoted.text
    return {"project": promoted.json()["project_id"]}


def listed(client, headers):
    return [e["project_id"] for e in client.get(CATALOG, headers=headers).json()]


def launch(client, headers, project_id, key="k"):
    return client.post(
        f"/api/adventures/catalog/{project_id}/games",
        headers=headers,
        json={"request_key": key, "collect_duration_sec": 30, "voting_duration_sec": 20, "roll_duration_sec": 15},
    )


def test_unlisting_hides_the_world_from_the_catalog_and_from_foreign_launch(client, root, admin, world):
    pid = world["project"]
    assert pid in listed(client, admin)
    r = client.put(f"{BASE}/{pid}/catalog", headers=root, json={"listed": False})
    assert r.status_code == 200 and r.json()["listed"] is False
    assert pid not in listed(client, admin)
    assert launch(client, admin, pid).status_code == 404  # no way around the catalog
    assert (
        client.post(
            f"/api/author/projects/{pid}/scenario-games",
            headers=root,
            json={"request_key": "author-own"},
        ).status_code
        == 201
    )  # the author keeps their own world in Studio
    assert client.get(BASE, headers=root).json()[0]["listed"] is False


def test_relisting_brings_the_world_back_and_running_games_are_untouched(client, root, admin, world):
    pid = world["project"]
    game = launch(client, admin, pid, key="before").json()["campaign_id"]
    client.put(f"{BASE}/{pid}/catalog", headers=root, json={"listed": False})
    assert client.get(f"/api/campaigns/{game}", headers=admin).status_code == 200  # a running game stays
    client.put(f"{BASE}/{pid}/catalog", headers=root, json={"listed": True})
    assert pid in listed(client, admin)
    assert launch(client, admin, pid, key="after").status_code == 201


def test_archiving_removes_the_project_from_the_list_and_the_catalog(client, root, admin, world):
    pid = world["project"]
    game = launch(client, admin, pid).json()["campaign_id"]
    assert client.post(f"{BASE}/{pid}/archive", headers=root).status_code == 204
    assert client.get(BASE, headers=root).json() == []
    assert pid not in listed(client, admin)
    assert launch(client, admin, pid, key="new").status_code == 404
    assert client.get(f"{BASE}/{pid}", headers=root).status_code == 404
    assert client.get(f"/api/campaigns/{game}", headers=admin).status_code == 200  # games already started go on


def test_only_the_author_changes_visibility(client, root, admin, world):
    pid = world["project"]
    assert client.put(f"{BASE}/{pid}/catalog", headers=admin, json={"listed": False}).status_code == 404
    assert client.post(f"{BASE}/{pid}/archive", headers=admin).status_code == 404
    assert pid in listed(client, admin)
