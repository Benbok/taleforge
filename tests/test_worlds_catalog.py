import copy
from uuid import uuid4

from tests.conftest import login
from tests.test_adventure_drafts import technical_v2_graph


def make_player(client, root, name="Игрок"):
    r = client.post("/api/admin/users", json={"name": name, "password": "secret1", "platform_role": "player"}, headers=root)
    assert r.status_code == 201, r.text
    return login(client, name, "secret1")

KEYS = {
    "version_id",
    "project_id",
    "title",
    "author_name",
    "version",
    "public_summary",
    "published_at",
    "cover_thumbnail_url",
    "imported_adventure",
}


def catalog(client, headers):
    return client.get("/api/adventures/catalog", headers=headers)


def create_v2_project(client, headers, *, title="Технический сценарий", listed=True):
    doc = technical_v2_graph()
    doc["adventure"]["title"] = title
    doc["adventure"]["facts"][0]["description"] = "SECRET-FACT"
    draft_id = str(uuid4())
    put = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=headers,
        json={"expected_revision": 0, "document": doc},
    )
    assert put.status_code == 200, put.text
    promoted = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=headers,
        json={"expected_revision": 1},
    )
    assert promoted.status_code == 200, promoted.text
    project_id = promoted.json()["project_id"]
    if not listed:
        res = client.put(
            f"/api/author/projects/{project_id}/catalog",
            headers=headers,
            json={"listed": False},
        )
        assert res.status_code == 200
    return project_id, doc


def test_catalog_lists_only_listed_v2_projects(client, root, admin):
    # Unpromoted drafts are not in the v2 catalog.
    draft_only = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{draft_only}",
        headers=admin,
        json={"expected_revision": 0, "document": technical_v2_graph()},
    ).status_code == 200

    p1, _ = create_v2_project(client, root, title="Видимый v2")
    create_v2_project(client, admin, title="Скрытый v2", listed=False)

    rows = catalog(client, admin).json()
    assert len(rows) == 1
    assert rows[0]["project_id"] == p1
    assert rows[0]["title"] == "Видимый v2"
    assert rows[0]["author_name"] == "root"
    assert rows[0]["version"] == 1
    assert rows[0]["imported_adventure"] is True


def test_catalog_has_only_public_keys(client, root):
    create_v2_project(client, root)
    res = catalog(client, root)
    rows = res.json()
    assert rows and set(rows[0]) == KEYS
    assert "SECRET-FACT" not in res.text


def test_catalog_requires_login(client):
    assert catalog(client, {}).status_code == 401


def test_catalog_visible_to_player_and_launch_pins_exact_v2_revision(client, root, admin):
    project_id, doc = create_v2_project(client, root, title="Каталог v2")
    player = make_player(client, root)
    listed = catalog(client, player)
    assert listed.status_code == 200 and len(listed.json()) == 1

    # Admin launches revision 1 from catalog
    launched_r1 = client.post(
        f"/api/adventures/catalog/{project_id}/games",
        headers=admin,
        json={"request_key": f"cat-r1-{uuid4()}", "players": 2},
    )
    assert launched_r1.status_code == 201, launched_r1.text
    assert launched_r1.json()["draft_revision"] == 1
    assert launched_r1.json()["schema_version"] == 2
    cid_r1 = launched_r1.json()["campaign_id"]

    # Owner saves revision 2; catalog now serves revision 2, while r1 session stays pinned to revision 1
    doc2 = copy.deepcopy(doc)
    doc2["adventure"]["title"] = "Каталог v2 · рев 2"
    saved2 = client.put(
        f"/api/author/projects/{project_id}/adventure-document",
        headers=root,
        json={"expected_revision": 1, "document": doc2},
    )
    assert saved2.status_code == 200
    assert catalog(client, player).json()[0]["version"] == 2

    launched_r2 = client.post(
        f"/api/adventures/catalog/{project_id}/games",
        headers=admin,
        json={"request_key": f"cat-r2-{uuid4()}", "players": 2},
    )
    assert launched_r2.status_code == 201
    assert launched_r2.json()["draft_revision"] == 2

    camp_r1 = client.get(f"/api/campaigns/{cid_r1}", headers=admin).json()
    assert camp_r1["scenario"]["draft_revision"] == 1
