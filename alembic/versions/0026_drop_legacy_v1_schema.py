"""Drop legacy v1/Studio/PDF-module columns and tables after data cutover."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "universal_0026"
down_revision = "universal_0025"
branch_labels = None
depends_on = None


def _drop_column_and_fks(table_name: str, column_name: str) -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    fks = [
        fk["name"]
        for fk in inspector.get_foreign_keys(table_name)
        if column_name in fk["constrained_columns"] and fk.get("name")
    ]
    indexes = [
        ix["name"]
        for ix in inspector.get_indexes(table_name)
        if column_name in ix["column_names"] and ix.get("name")
    ]
    if conn.dialect.name == "sqlite":
        with op.batch_alter_table(table_name) as batch:
            for fk_name in fks:
                batch.drop_constraint(fk_name, type_="foreignkey")
            for ix_name in indexes:
                batch.drop_index(ix_name)
            batch.drop_column(column_name)
    else:
        for fk_name in fks:
            op.drop_constraint(fk_name, table_name, type_="foreignkey")
        for ix_name in indexes:
            op.drop_index(ix_name, table_name=table_name)
        op.drop_column(table_name, column_name)


def upgrade():
    conn = op.get_bind()
    ctx = op.get_context()
    if (
        conn.dialect.name == "sqlite"
        and ctx._transaction is None
        and conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
        and conn.execute(sa.text("SELECT 1 FROM campaigns LIMIT 1")).scalar()
    ):
        raise RuntimeError("Upgrade populated SQLite databases with alembic upgrade head outside a caller transaction.")
    if conn.dialect.name == "sqlite" and ctx._transaction is not None:
        with ctx.autocommit_block():
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            try:
                _drop_column_and_fks("campaigns", "adventure_version_id")
                _drop_column_and_fks("llm_calls", "author_job_id")
                _drop_column_and_fks("scenario_sessions", "turn_limit")
                op.drop_table("adventure_versions")
                op.drop_table("author_jobs")
                op.drop_table("adventure_modules")
            finally:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    else:
        _drop_column_and_fks("campaigns", "adventure_version_id")
        _drop_column_and_fks("llm_calls", "author_job_id")
        _drop_column_and_fks("scenario_sessions", "turn_limit")
        op.drop_table("adventure_versions")
        op.drop_table("author_jobs")
        op.drop_table("adventure_modules")


def downgrade():
    raise RuntimeError("Downgrade of legacy schema removal requires restoring from pre-cutover backup.")
