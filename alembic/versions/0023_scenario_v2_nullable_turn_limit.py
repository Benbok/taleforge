"""Make scenario_sessions.turn_limit nullable for schema_version=2 graph sessions."""

import sqlalchemy as sa
from alembic import op

revision = "universal_0023"
down_revision = "universal_0022"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("scenario_sessions") as batch_op:
        batch_op.alter_column("turn_limit", existing_type=sa.Integer(), nullable=True)


def downgrade():
    op.execute("UPDATE scenario_sessions SET turn_limit = 30 WHERE turn_limit IS NULL")
    with op.batch_alter_table("scenario_sessions") as batch_op:
        batch_op.alter_column("turn_limit", existing_type=sa.Integer(), nullable=False)
