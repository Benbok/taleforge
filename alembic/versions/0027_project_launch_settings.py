"""Persist per-project defaults for test scenario game launch settings."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "universal_0027"
down_revision = "universal_0026"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("author_projects") as batch:
        batch.add_column(
            sa.Column("collect_duration_sec", sa.Integer(), nullable=False, server_default="120")
        )
        batch.add_column(
            sa.Column("voting_duration_sec", sa.Integer(), nullable=False, server_default="60")
        )
        batch.add_column(
            sa.Column("roll_duration_sec", sa.Integer(), nullable=False, server_default="60")
        )
        batch.add_column(sa.Column("players", sa.Integer(), nullable=False, server_default="4"))


def downgrade():
    with op.batch_alter_table("author_projects") as batch:
        batch.drop_column("players")
        batch.drop_column("roll_duration_sec")
        batch.drop_column("voting_duration_sec")
        batch.drop_column("collect_duration_sec")
