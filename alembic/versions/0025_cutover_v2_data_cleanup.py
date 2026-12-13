"""Remove legacy Studio projects, v1 revisions, publications, PDF modules, and their campaigns."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.core.authoring.cutover import inspect_cutover

revision = "universal_0025"
down_revision = "universal_0024"
branch_labels = None
depends_on = None


def _delete_by_ids(conn: sa.Connection, table_name: str, column_name: str, ids: list[str]) -> None:
    if not ids:
        return
    tbl = sa.table(table_name, sa.column(column_name, sa.String()))
    conn.execute(tbl.delete().where(tbl.c[column_name].in_(ids)))


def upgrade():
    conn = op.get_bind()

    inventory = inspect_cutover(conn)

    # 1. Remove old scenario sessions before touching projects, campaigns, or draft revisions.
    _delete_by_ids(conn, "scenario_sessions", "id", inventory.delete_scenario_session_ids)

    # 2. Remove old game campaigns (clears fk_campaign_adventure_version before deleting adventure_versions).
    _delete_by_ids(conn, "campaigns", "id", inventory.delete_game_campaign_ids)

    # 3. Remove llm_calls tied to author_jobs and remove author_jobs.
    job_ids = [
        str(row[0])
        for row in conn.execute(sa.text("SELECT id FROM author_jobs"))
    ]
    if job_ids:
        llm_tbl = sa.table("llm_calls", sa.column("author_job_id", sa.String()))
        conn.execute(llm_tbl.delete().where(llm_tbl.c.author_job_id.in_(sorted(job_ids))))
        _delete_by_ids(conn, "author_jobs", "id", job_ids)

    # 4. Remove all legacy adventure_versions (published studio snapshots).
    conn.execute(sa.text("UPDATE campaigns SET adventure_version_id = NULL WHERE adventure_version_id IS NOT NULL"))
    conn.execute(sa.text("DELETE FROM adventure_versions"))

    # 5. Remove old author_projects before removing their workspace campaigns.
    _delete_by_ids(conn, "author_projects", "id", inventory.delete_project_ids)

    # 6. Remove old workspace campaigns.
    _delete_by_ids(conn, "campaigns", "id", inventory.delete_workspace_campaign_ids)

    # 7. Remove v1 draft revisions (no longer referenced by any kept project or scenario_session).
    if inventory.delete_revision_keys:
        rev_tbl = sa.table(
            "imported_adventure_draft_revisions",
            sa.column("draft_id", sa.String()),
            sa.column("revision", sa.Integer()),
        )
        for did, rev in sorted(inventory.delete_revision_keys):
            conn.execute(rev_tbl.delete().where((rev_tbl.c.draft_id == did) & (rev_tbl.c.revision == rev)))

    # 8. Remove module-specific content_records and content_packs (preserving dnd5e-srd and v2 packs).
    if inventory.delete_module_packs:
        rec_tbl = sa.table(
            "content_records",
            sa.column("pack_id", sa.String()),
            sa.column("pack_version", sa.String()),
        )
        pack_tbl = sa.table(
            "content_packs",
            sa.column("id", sa.String()),
            sa.column("version", sa.String()),
        )
        for pid, ver in sorted(inventory.delete_module_packs):
            conn.execute(rec_tbl.delete().where((rec_tbl.c.pack_id == pid) & (rec_tbl.c.pack_version == ver)))
            conn.execute(pack_tbl.delete().where((pack_tbl.c.id == pid) & (pack_tbl.c.version == ver)))

    # 9. Remove all legacy PDF module rows.
    conn.execute(sa.text("DELETE FROM adventure_modules"))


def downgrade():
    raise RuntimeError("Downgrade of legacy data cleanup requires restoring from pre-cutover backup.")
