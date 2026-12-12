"""Store the system-wide image generation provider."""

import sqlalchemy as sa
from alembic import op

revision = "universal_0024"
down_revision = "universal_0023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "image_generation_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_image_generation_singleton"),
        sa.CheckConstraint("provider IN ('comfyui', 'gemini')", name="ck_image_generation_provider"),
    )


def downgrade():
    op.drop_table("image_generation_settings")
