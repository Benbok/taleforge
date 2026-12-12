"""Link an author project to the exact imported adventure revision."""

import sqlalchemy as sa
from alembic import op

revision = "universal_0020"
down_revision = "universal_0019"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("author_projects") as batch:
        batch.add_column(sa.Column("imported_draft_id", sa.String(36)))
        batch.add_column(sa.Column("imported_draft_revision", sa.Integer()))
        batch.create_unique_constraint("uq_author_project_imported_draft", ["imported_draft_id"])
        batch.create_foreign_key(
            "fk_author_project_imported_draft",
            "imported_adventure_draft_revisions",
            ["imported_draft_id", "imported_draft_revision"],
            ["draft_id", "revision"],
        )


def downgrade():
    with op.batch_alter_table("author_projects") as batch:
        batch.drop_constraint("fk_author_project_imported_draft", type_="foreignkey")
        batch.drop_constraint("uq_author_project_imported_draft", type_="unique")
        batch.drop_column("imported_draft_revision")
        batch.drop_column("imported_draft_id")
