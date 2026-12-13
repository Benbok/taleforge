"""Inventory and classification helpers for cutting over from legacy Studio / v1 / PDF modules to JSON v2."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

import sqlalchemy as sa


@dataclass(frozen=True)
class CutoverInventory:
    keep_project_ids: list[str]
    delete_project_ids: list[str]
    keep_revision_keys: list[tuple[str, int]]
    delete_revision_keys: list[tuple[str, int]]
    delete_version_ids: list[str]
    delete_module_ids: list[str]
    delete_module_packs: list[tuple[str, str]]
    keep_packs: list[tuple[str, str]]
    keep_scenario_session_ids: list[str]
    delete_scenario_session_ids: list[str]
    keep_campaign_ids: list[str]
    delete_workspace_campaign_ids: list[str]
    delete_game_campaign_ids: list[str]
    unclear_campaign_ids: list[str]
    unclear_scenario_session_ids: list[str]
    library_characters_count: int
    users_count: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["module_media_candidates"] = [f"modules/{module_id}/" for module_id in self.delete_module_ids]
        data["counts"] = {
            "keep_projects": len(self.keep_project_ids),
            "delete_projects": len(self.delete_project_ids),
            "keep_revisions": len(self.keep_revision_keys),
            "delete_revisions": len(self.delete_revision_keys),
            "delete_versions": len(self.delete_version_ids),
            "delete_modules": len(self.delete_module_ids),
            "delete_module_packs": len(self.delete_module_packs),
            "keep_packs": len(self.keep_packs),
            "keep_scenario_sessions": len(self.keep_scenario_session_ids),
            "delete_scenario_sessions": len(self.delete_scenario_session_ids),
            "keep_campaigns": len(self.keep_campaign_ids),
            "delete_workspace_campaigns": len(self.delete_workspace_campaign_ids),
            "delete_game_campaigns": len(self.delete_game_campaign_ids),
            "unclear_campaigns": len(self.unclear_campaign_ids),
            "unclear_scenario_sessions": len(self.unclear_scenario_session_ids),
            "library_characters": self.library_characters_count,
            "users": self.users_count,
        }
        return data


def _parse_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _pack_refs_from_chain(chain: Any) -> set[tuple[str, str]]:
    parsed = _parse_json(chain)
    refs: set[tuple[str, str]] = set()
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] and item[1]:
                refs.add((str(item[0]), str(item[1])))
    return refs


def inspect_cutover(conn: sa.Connection) -> CutoverInventory:
    """Classify records using the universal_0024 schema consumed by migration universal_0025."""
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())

    projects = (
        list(
            conn.execute(
                sa.text(
                    "SELECT id, workspace_campaign_id, imported_draft_id, imported_draft_revision FROM author_projects"
                )
            )
        )
        if "author_projects" in tables
        else []
    )
    revisions = (
        list(conn.execute(sa.text("SELECT draft_id, revision, document FROM imported_adventure_draft_revisions")))
        if "imported_adventure_draft_revisions" in tables
        else []
    )
    versions = (
        list(conn.execute(sa.text("SELECT id, project_id FROM adventure_versions")))
        if "adventure_versions" in tables
        else []
    )
    modules = (
        list(conn.execute(sa.text("SELECT id, pack_id, pack_version FROM adventure_modules")))
        if "adventure_modules" in tables
        else []
    )
    packs = (
        list(conn.execute(sa.text("SELECT id, version FROM content_packs")))
        if "content_packs" in tables
        else []
    )
    legacy_version_column = (
        "adventure_version_id"
        if "campaigns" in tables
        and any(col["name"] == "adventure_version_id" for col in inspector.get_columns("campaigns"))
        else "NULL"
    )
    campaigns = (
        list(
            conn.execute(
                sa.text(f"SELECT id, {legacy_version_column}, pack_id, pack_version, content_chain FROM campaigns")
            )
        )
        if "campaigns" in tables
        else []
    )
    sessions = (
        list(conn.execute(sa.text(
            "SELECT id, campaign_id, project_id, draft_id, draft_revision FROM scenario_sessions"
        )))
        if "scenario_sessions" in tables
        else []
    )
    lib_count = (
        int(conn.execute(sa.text("SELECT count(*) FROM library_characters")).scalar_one())
        if "library_characters" in tables
        else 0
    )
    users_count = int(conn.execute(sa.text("SELECT count(*) FROM users")).scalar_one()) if "users" in tables else 0

    v2_revs: set[tuple[str, int]] = set()
    old_revs: set[tuple[str, int]] = set()
    for draft_id, rev, raw_doc in revisions:
        doc = _parse_json(raw_doc)
        key = (str(draft_id), int(rev))
        if isinstance(doc, dict) and doc.get("schema_version") == 2:
            v2_revs.add(key)
        else:
            old_revs.add(key)

    keep_projects: set[str] = set()
    delete_projects: set[str] = set()
    keep_workspaces: set[str] = set()
    delete_workspaces: set[str] = set()
    for pid, workspace_cid, draft_id, draft_rev in projects:
        if draft_id is not None and draft_rev is not None and (str(draft_id), int(draft_rev)) in v2_revs:
            keep_projects.add(str(pid))
            keep_workspaces.add(str(workspace_cid))
        else:
            delete_projects.add(str(pid))
            delete_workspaces.add(str(workspace_cid))

    keep_sessions: set[str] = set()
    delete_sessions: set[str] = set()
    unclear_sessions: set[str] = set()
    keep_session_campaigns: set[str] = set()
    delete_session_campaigns: set[str] = set()
    unclear_session_campaigns: set[str] = set()
    for sid, cid, pid, draft_id, draft_rev in sessions:
        rev_key = (str(draft_id), int(draft_rev))
        if str(pid) in keep_projects and rev_key in v2_revs:
            keep_sessions.add(str(sid))
            keep_session_campaigns.add(str(cid))
        elif str(pid) in delete_projects or rev_key in old_revs:
            delete_sessions.add(str(sid))
            delete_session_campaigns.add(str(cid))
        else:
            unclear_sessions.add(str(sid))
            unclear_session_campaigns.add(str(cid))

    keep_campaigns = keep_workspaces | keep_session_campaigns
    campaigns_by_id = {str(c[0]): c for c in campaigns}

    packs_used_by_kept: set[tuple[str, str]] = set()
    for cid in keep_campaigns | unclear_session_campaigns:
        row = campaigns_by_id.get(cid)
        if row is None:
            continue
        _, _, pack_id, pack_ver, chain = row
        if pack_id and pack_ver:
            packs_used_by_kept.add((str(pack_id), str(pack_ver)))
        packs_used_by_kept |= _pack_refs_from_chain(chain)

    module_pack_candidates = {
        (str(pack_id), str(pack_ver))
        for _, pack_id, pack_ver in modules
        if pack_id and pack_ver
    }
    module_ids = {str(mid) for mid, _, _ in modules}
    if module_ids and "content_records" in tables:
        historical_records = conn.execute(
            sa.text("SELECT pack_id, pack_version, data FROM content_records WHERE kind = 'adventure'")
        )
        for pack_id, pack_version, raw_data in historical_records:
            data = _parse_json(raw_data)
            if isinstance(data, dict) and str(data.get("module_id")) in module_ids:
                module_pack_candidates.add((str(pack_id), str(pack_version)))
    module_pack_candidates = {pair for pair in module_pack_candidates if pair[0] != "dnd5e-srd"}
    delete_module_packs = module_pack_candidates - packs_used_by_kept
    all_packs = {(str(pid), str(ver)) for pid, ver in packs}
    keep_packs = all_packs - delete_module_packs

    delete_version_ids = {str(vid) for vid, _ in versions}

    delete_game_campaigns: set[str] = set()
    unclear_campaigns: set[str] = set()

    for cid, adv_ver_id, pack_id, pack_ver, chain in campaigns:
        cid_s = str(cid)
        if cid_s in keep_campaigns or cid_s in delete_workspaces:
            continue
        if cid_s in unclear_session_campaigns:
            unclear_campaigns.add(cid_s)
            continue
        if cid_s in delete_session_campaigns:
            delete_game_campaigns.add(cid_s)
            continue
        if adv_ver_id is not None:
            delete_game_campaigns.add(cid_s)
            continue
        c_packs = _pack_refs_from_chain(chain)
        if pack_id and pack_ver:
            c_packs.add((str(pack_id), str(pack_ver)))
        if c_packs & module_pack_candidates:
            delete_game_campaigns.add(cid_s)
            continue
        unclear_campaigns.add(cid_s)

    return CutoverInventory(
        keep_project_ids=sorted(keep_projects),
        delete_project_ids=sorted(delete_projects),
        keep_revision_keys=sorted(v2_revs),
        delete_revision_keys=sorted(old_revs),
        delete_version_ids=sorted(delete_version_ids),
        delete_module_ids=sorted(module_ids),
        delete_module_packs=sorted(delete_module_packs),
        keep_packs=sorted(keep_packs),
        keep_scenario_session_ids=sorted(keep_sessions),
        delete_scenario_session_ids=sorted(delete_sessions),
        keep_campaign_ids=sorted(keep_campaigns),
        delete_workspace_campaign_ids=sorted(delete_workspaces),
        delete_game_campaign_ids=sorted(delete_game_campaigns),
        unclear_campaign_ids=sorted(unclear_campaigns),
        unclear_scenario_session_ids=sorted(unclear_sessions),
        library_characters_count=lib_count,
        users_count=users_count,
    )


async def _print_inventory() -> None:
    import os

    from sqlalchemy.ext.asyncio import create_async_engine

    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("Set DATABASE_URL to a copy of the pre-cutover database.")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            inventory = await conn.run_sync(inspect_cutover)
            print(json.dumps(inventory.to_dict(), ensure_ascii=False, indent=2))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    import asyncio

    asyncio.run(_print_inventory())
