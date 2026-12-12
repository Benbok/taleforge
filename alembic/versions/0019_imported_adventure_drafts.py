"""Store private revisions of imported adventure documents."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "universal_0019"
down_revision = "universal_0018"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "imported_adventure_draft_revisions",
        sa.Column("draft_id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("owner_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("document", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_imported_adventure_draft_revisions_owner_id",
        "imported_adventure_draft_revisions", ["owner_id"],
    )


def downgrade():
    op.drop_table("imported_adventure_draft_revisions")
