"""Tests for JSON v2 cutover inventory and Alembic data cleanup migration."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.core.authoring.cutover import inspect_cutover
from app.db.session import make_engine
from tests.test_adventure_drafts import example_v2


def _alembic_cfg(monkeypatch, async_db_url: str) -> Config:
    monkeypatch.setenv("DATABASE_URL", async_db_url)
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    return cfg


def _seed_campaign(conn: sa.Connection, cid: str, owner_id: str, name: str, purpose: str, **extra) -> None:
    now = datetime.now(UTC)
    conn.execute(
        sa.text(
            """
            INSERT INTO campaigns (
                id, owner_id, name, purpose, adventure_version_id, status,
                ruleset_id, ruleset_version, pack_id, pack_version, public_intro,
                difficulty, party_size_recommended, settings, brief, last_seq,
                world_revision, content_chain, created_at, updated_at
            ) VALUES (
                :id, :owner_id, :name, :purpose, :adventure_version_id, 'lobby',
                'universal', '2.0', :pack_id, :pack_version, '',
                'normal', 4, '{}', '{}', 0,
                0, :content_chain, :now, :now
            )
            """
        ),
        {
            "id": cid,
            "owner_id": owner_id,
            "name": name,
            "purpose": purpose,
            "adventure_version_id": extra.get("adventure_version_id"),
            "pack_id": extra.get("pack_id"),
            "pack_version": extra.get("pack_version"),
            "content_chain": json.dumps(extra.get("content_chain") or []),
            "now": now,
        },
    )


@pytest.fixture(params=["sqlite", "postgresql"])
def migration_url(request, tmp_path):
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'cutover.db'}"
    url = os.getenv("TALEFORGE_TEST_EMPTY_CUTOVER_DATABASE_URL")
    if not url:
        pytest.skip("requires a disposable PostgreSQL database")
    return url


def _run_database_check(url, check, *, write=False):
    async def run():
        engine = make_engine(url)
        try:
            async with (engine.begin() if write else engine.connect()) as conn:
                return await conn.run_sync(check)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_cutover_inventory_and_data_cleanup_migration(migration_url, monkeypatch):
    cfg = _alembic_cfg(monkeypatch, migration_url)
    assert not _run_database_check(migration_url, lambda conn: sa.inspect(conn).get_table_names())
    command.upgrade(cfg, "universal_0024")

    now = datetime.now(UTC)
    v1_doc = json.dumps({**example_v2(), "schema_version": 1}, ensure_ascii=False)
    v2_doc = json.dumps(example_v2(), ensure_ascii=False)

    def seed(conn):
        conn.execute(
            sa.text(
                "INSERT INTO users (id, name, password_hash, platform_role, created_at) "
                "VALUES ('u_admin', 'Автор', 'hash', 'admin', :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO library_characters (id, owner_user_id, name, revision, sheet, public_bio, "
                "private_backstory, personality, created_at, updated_at) "
                "VALUES ('lc_hero', 'u_admin', 'Герой', 1, '{}', '', '', '{}', :now, :now)"
            ),
            {"now": now},
        )
        # Shared base pack + PDF module pack
        conn.execute(
            sa.text(
                "INSERT INTO content_packs (id, version, name, manifest, checksum, imported_at, import_report) "
                "VALUES ('dnd5e-srd', '0.5.11', 'SRD', '{}', 'chk_srd', :now, '{}'), "
                "('module-crypt', '0.2.0', 'Склеп PDF', '{}', 'chk_mod', :now, '{}'), "
                "('module-crypt', '0.1.0', 'Склеп PDF', '{}', 'chk_shared', :now, '{}'), "
                "('old-slug', '0.1.0', 'Склеп PDF', '{}', 'chk_old', :now, '{}')"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO content_records (pack_id, pack_version, id, kind, status, name, data) "
                "VALUES ('dnd5e-srd', '0.5.11', 'rule.base', 'rule', 'canon', 'SRD Rule', '{}'), "
                "('module-crypt', '0.2.0', 'loc.crypt', 'location', 'canon', 'Crypt', '{}'), "
                "('module-crypt', '0.1.0', 'adventure.crypt', 'adventure', 'canon', 'Crypt', :ownership), "
                "('old-slug', '0.1.0', 'adventure.crypt', 'adventure', 'canon', 'Crypt', :ownership)"
            ),
            {"ownership": json.dumps({"module_id": "mod_pdf"})},
        )
        conn.execute(
            sa.text(
                "INSERT INTO adventure_modules (id, title, status, source_name, pages, text_chars, note, draft, "
                "warnings, maps, pack_id, pack_version, created_by, created_at, updated_at) "
                "VALUES ('mod_pdf', 'Склеп PDF', 'published', 'book.pdf', 10, 1000, '', '{}', '[]', '[]', "
                "'module-crypt', '0.2.0', 'u_admin', :now, :now)"
            ),
            {"now": now},
        )

        # Draft revisions: unpromoted v1, unpromoted v2, and mixed project (rev 1=v1, rev 2=v2)
        conn.execute(
            sa.text(
                "INSERT INTO imported_adventure_draft_revisions "
                "(draft_id, revision, owner_id, title, document, created_at) "
                "VALUES "
                "('draft_v1_only', 1, 'u_admin', 'Старый v1 черновик', :v1, :now), "
                "('draft_v2_only', 1, 'u_admin', 'Новый v2 черновик', :v2, :now), "
                "('draft_mixed', 1, 'u_admin', 'Смешанный v1', :v1, :now), "
                "('draft_mixed', 2, 'u_admin', 'Смешанный v2', :v2, :now)"
            ),
            {"v1": v1_doc, "v2": v2_doc, "now": now},
        )

        # Workspaces & projects: old studio project + current-v2 project
        _seed_campaign(conn, "c_old_ws", "u_admin", "Старый мир", "author_workspace")
        _seed_campaign(conn, "c_v2_ws", "u_admin", "Новый мир v2", "author_workspace")
        conn.execute(
            sa.text(
                "INSERT INTO author_projects (id, owner_id, title, workspace_campaign_id, draft_revision, "
                "imported_draft_id, imported_draft_revision, dependencies, created_at, updated_at) VALUES "
                "('ap_old', 'u_admin', 'Старый мир', 'c_old_ws', 1, NULL, NULL, '{}', :now, :now), "
                "('ap_v2', 'u_admin', 'Новый мир v2', 'c_v2_ws', 1, 'draft_mixed', 2, '{}', :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO author_jobs (id, project_id, stage, target_ref, input_digest, source_revision, status, "
                "request_key, request_digest, attempt_count, reserved_usd, operation_refs, result, "
                "created_at, updated_at) VALUES "
                "('aj_old', 'ap_old', 'lore', '', 'd1', 1, 'ready', 'rk1', 'rd1', 0, 0.0, '[]', '{}', :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO llm_calls (id, campaign_id, author_job_id, purpose, model, tokens_in, tokens_out, "
                "tokens_reasoning, cost, latency_ms, created_at) "
                "VALUES ('llm_old', 'c_old_ws', 'aj_old', 'lore', 'm', 1, 1, 0, 0.0, 1, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO adventure_versions (id, project_id, version, schema_version, source_revision, "
                "source_digest, publish_request_key, publish_input_digest, public_summary, bundle, "
                "validation_report, published_at) "
                "VALUES ('av_old', 'ap_old', 1, 1, 1, 'sd', 'pk', 'pid', '{}', '{}', '{}', :now)"
            ),
            {"now": now},
        )

        # Old published campaign, PDF module campaign, v1 scenario session on mixed project, and live v2 session
        _seed_campaign(conn, "c_old_pub", "u_admin", "Игра по публикации", "game", adventure_version_id="av_old")
        _seed_campaign(
            conn,
            "c_mod",
            "u_admin",
            "Игра по PDF-модулю",
            "game",
            pack_id="module-crypt",
            pack_version="0.1.0",
            content_chain=[["dnd5e-srd", "0.5.11"], ["module-crypt", "0.1.0"]],
        )
        _seed_campaign(conn, "c_ss_v1", "u_admin", "Партия от старой v1-ревизии", "game")
        _seed_campaign(
            conn, "c_old_slug", "u_admin", "Исторический PDF", "game", pack_id="old-slug", pack_version="0.1.0",
        )
        _seed_campaign(
            conn, "c_ss_v2", "u_admin", "Рабочая партия v2", "game",
            adventure_version_id="av_old", content_chain=[["module-crypt", "0.1.0"]],
        )
        _seed_campaign(conn, "c_unclear", "u_admin", "Без связи с источником", "game")

        conn.execute(
            sa.text(
                "INSERT INTO scenario_sessions (id, campaign_id, project_id, draft_id, draft_revision, "
                "request_key, input_digest, status, settings_locked, turn_limit, collect_duration_sec, "
                "voting_duration_sec, roll_duration_sec, turns_played, current_round_number, state, "
                "created_at, updated_at) VALUES "
                "('ss_old_v1', 'c_ss_v1', 'ap_v2', 'draft_mixed', 1, 'rk_v1', 'id1', 'active', true, 30, 60, 60, 60, "
                "1, 1, '{\"schema_version\": 1}', :now, :now), "
                "('ss_live_v2', 'c_ss_v2', 'ap_v2', 'draft_mixed', 2, 'rk_v2', 'id2', "
                "'active', true, NULL, 60, 60, 60, "
                "1, 1, '{\"schema_version\": 2}', :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO scenario_rounds "
                "(id, session_id, round_number, phase, participants, cards, created_at, updated_at) VALUES "
                "('round_old', 'ss_old_v1', 1, 'completed', '[]', '[]', :now, :now), "
                "('round_live', 'ss_live_v2', 1, 'completed', '[]', '[]', :now, :now)"
            ),
            {"now": now},
        )

    _run_database_check(migration_url, seed, write=True)

    def check_before(conn):
        before = inspect_cutover(conn)
        assert before.keep_project_ids == ["ap_v2"]
        assert before.delete_project_ids == ["ap_old"]
        assert before.keep_revision_keys == [("draft_mixed", 2), ("draft_v2_only", 1)]
        assert before.delete_revision_keys == [("draft_mixed", 1), ("draft_v1_only", 1)]
        assert before.delete_version_ids == ["av_old"]
        assert before.delete_module_ids == ["mod_pdf"]
        assert before.delete_module_packs == [("module-crypt", "0.2.0"), ("old-slug", "0.1.0")]
        assert before.keep_packs == [("dnd5e-srd", "0.5.11"), ("module-crypt", "0.1.0")]
        assert before.keep_scenario_session_ids == ["ss_live_v2"]
        assert before.delete_scenario_session_ids == ["ss_old_v1"]
        assert before.keep_campaign_ids == ["c_ss_v2", "c_v2_ws"]
        assert before.delete_workspace_campaign_ids == ["c_old_ws"]
        assert before.delete_game_campaign_ids == ["c_mod", "c_old_pub", "c_old_slug", "c_ss_v1"]
        assert before.unclear_campaign_ids == ["c_unclear"]
        assert before.unclear_scenario_session_ids == []
        assert before.library_characters_count == 1

    _run_database_check(migration_url, check_before)

    # Run data cleanup migration
    command.upgrade(cfg, "universal_0025")

    def check_after(conn):
        after = inspect_cutover(conn)
        assert after.keep_project_ids == ["ap_v2"]
        assert after.delete_project_ids == []
        assert after.keep_revision_keys == [("draft_mixed", 2), ("draft_v2_only", 1)]
        assert after.delete_revision_keys == []
        assert after.delete_version_ids == []
        assert after.delete_module_ids == []
        assert after.delete_module_packs == []
        assert after.keep_packs == [("dnd5e-srd", "0.5.11"), ("module-crypt", "0.1.0")]
        assert after.keep_scenario_session_ids == ["ss_live_v2"]
        assert after.delete_scenario_session_ids == []
        assert after.keep_campaign_ids == ["c_ss_v2", "c_v2_ws"]
        assert after.delete_workspace_campaign_ids == []
        assert after.delete_game_campaign_ids == []
        assert after.unclear_campaign_ids == ["c_unclear"]
        assert after.library_characters_count == 1
        assert after.users_count == 1
        assert conn.execute(sa.text("SELECT count(*) FROM author_jobs")).scalar_one() == 0
        assert conn.execute(sa.text("SELECT count(*) FROM content_records")).scalar_one() == 2
        return after

    after_inventory = _run_database_check(migration_url, check_after)

    # Upgrade past universal_0026 to drop legacy tables and columns
    command.upgrade(cfg, "head")

    def check_head(conn):
        ver = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
        assert ver == "universal_0026"
        inspector = sa.inspect(conn)
        for dropped in ("adventure_modules", "adventure_versions", "author_jobs"):
            assert dropped not in inspector.get_table_names()
        assert inspect_cutover(conn) == after_inventory
        assert conn.execute(sa.text("SELECT id FROM scenario_rounds")).scalars().all() == ["round_live"]
        if conn.dialect.name == "sqlite":
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []

    _run_database_check(migration_url, check_head)


def test_cutover_migration_succeeds_on_empty_database(tmp_path, monkeypatch):
    db_file = tmp_path / "empty.db"
    cfg = _alembic_cfg(monkeypatch, f"sqlite+aiosqlite:///{db_file}")
    command.upgrade(cfg, "head")
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.connect() as conn:
        ver = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
        assert ver == "universal_0026"
    engine.dispose()
