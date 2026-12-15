"""Real lifespan and migration installation, without metadata.create_all shortcuts."""

import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import login
from tests.test_adventure_drafts import technical_v2_graph
from tests.universal_helpers import create_hero


def test_fresh_boot_uses_universal_and_restart_keeps_real_library_hero(tmp_path):
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'fresh-install.db'}",
        superadmin_name="root",
        superadmin_password="rootpass",
        voicestudio_api_base="",
    )
    with TestClient(create_app(settings)) as client:
        headers = login(client, "root", "rootpass")
        hero_id = create_hero(client, headers)
        before = client.get(f"/api/me/characters/{hero_id}", headers=headers).json()
        draft_id = str(uuid4())
        saved = client.put(
            f"/api/author/adventure-drafts/{draft_id}",
            headers=headers,
            json={"expected_revision": 0, "document": technical_v2_graph()},
        )
        assert saved.status_code == 200, saved.text
        promoted = client.post(
            f"/api/author/adventure-drafts/{draft_id}/project",
            headers=headers,
            json={"expected_revision": saved.json()["revision"]},
        )
        assert promoted.status_code == 200, promoted.text
        launched = client.post(
            f"/api/author/projects/{promoted.json()['project_id']}/scenario-games",
            headers=headers,
            json={"request_key": "boot-game"},
        )
        assert launched.status_code == 201, launched.text
        campaign_id = launched.json()["campaign_id"]
        campaign = client.get(f"/api/campaigns/{campaign_id}", headers=headers).json()
        assert campaign["ruleset_id"] == "universal"
        assert campaign["ruleset_version"] == "universal.v1"
        assert campaign["scenario"]["schema_version"] == 2
    with TestClient(create_app(settings)) as client:
        headers = login(client, "root", "rootpass")
        assert client.get(f"/api/me/characters/{hero_id}", headers=headers).json() == before
        reloaded = client.get(f"/api/campaigns/{campaign_id}", headers=headers).json()
        assert reloaded["ruleset_id"] == "universal"
        assert reloaded["scenario"]["schema_version"] == 2
    with sqlite3.connect(tmp_path / "fresh-install.db") as connection:
        assert connection.execute("select version_num from alembic_version").fetchone() == ("universal_0027",)
        assert connection.execute("select count(*) from equipment_artworks").fetchone() == (0,)


def test_incompatible_database_remains_untouched_by_real_startup(tmp_path):
    path = tmp_path / "incompatible.db"
    with sqlite3.connect(path) as connection:
        connection.execute("create table old_heroes (id integer primary key, name text)")
        connection.execute("insert into old_heroes values (1, 'Preserve me')")
    settings = Settings(database_url=f"sqlite+aiosqlite:///{path}", voicestudio_api_base="")
    with pytest.raises(RuntimeError, match="universal database"):
        with TestClient(create_app(settings)):
            pass
    with sqlite3.connect(path) as connection:
        assert connection.execute("select * from old_heroes").fetchall() == [(1, "Preserve me")]
        assert connection.execute("select name from sqlite_master where type='table'").fetchall() == [("old_heroes",)]
