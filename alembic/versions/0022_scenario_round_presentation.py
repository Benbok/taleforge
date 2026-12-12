"""Store the scene and shared readiness for a scenario round."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "universal_0022"
down_revision = "universal_0021"
branch_labels = None
depends_on = None


def upgrade():
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column("scenario_rounds", sa.Column("presentation", json_type, nullable=True))


def downgrade():
    op.drop_column("scenario_rounds", "presentation")
