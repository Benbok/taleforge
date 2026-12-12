"""Add scenario_sessions, scenario_rounds, and scenario_entries tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "universal_0021"
down_revision = "universal_0020"
branch_labels = None
depends_on = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    op.create_table(
        "scenario_sessions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("campaign_id", sa.String(32), sa.ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("author_projects.id"), nullable=False),
        sa.Column("draft_id", sa.String(36), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("input_digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="lobby"),
        sa.Column("settings_locked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("turn_limit", sa.Integer(), nullable=False),
        sa.Column("collect_duration_sec", sa.Integer(), nullable=False),
        sa.Column("voting_duration_sec", sa.Integer(), nullable=False),
        sa.Column("roll_duration_sec", sa.Integer(), nullable=False),
        sa.Column("turns_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_round_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", JSON_TYPE, nullable=False),
        sa.Column("ending_id", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("campaign_id", name="uq_scenario_sessions_campaign_id"),
        sa.UniqueConstraint("project_id", "request_key", name="uq_scenario_session_request"),
        sa.ForeignKeyConstraint(
            ["draft_id", "draft_revision"],
            ["imported_adventure_draft_revisions.draft_id", "imported_adventure_draft_revisions.revision"],
            name="fk_scenario_session_draft_revision",
        ),
    )
    op.create_index("ix_scenario_sessions_project_id", "scenario_sessions", ["project_id"])

    op.create_table(
        "scenario_rounds",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "session_id", sa.String(32), sa.ForeignKey("scenario_sessions.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("round_number", sa.Integer(), nullable=False),
        sa.Column("phase", sa.String(24), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("participants", JSON_TYPE, nullable=False),
        sa.Column("cards", JSON_TYPE, nullable=False),
        sa.Column("selected_card_id", sa.String(64), nullable=True),
        sa.Column("selected_user_id", sa.String(32), nullable=True),
        sa.Column("selected_seat_id", sa.String(32), nullable=True),
        sa.Column("selected_text", sa.Text(), nullable=True),
        sa.Column("decision", JSON_TYPE, nullable=True),
        sa.Column("roll_result", JSON_TYPE, nullable=True),
        sa.Column("resolution", JSON_TYPE, nullable=True),
        sa.Column("turn_consumed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("session_id", "round_number", name="uq_scenario_round_number"),
    )
    op.create_index("ix_scenario_rounds_session_id", "scenario_rounds", ["session_id"])
    op.create_index("ix_scenario_rounds_phase_deadline", "scenario_rounds", ["phase", "deadline_at"])

    op.create_table(
        "scenario_entries",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("round_id", sa.String(32), sa.ForeignKey("scenario_rounds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seat_id", sa.String(32), sa.ForeignKey("seats.id", ondelete="CASCADE"), nullable=False),
        sa.Column("draft_text", sa.Text(), nullable=False),
        sa.Column("draft_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_text", sa.Text(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("vote_card_id", sa.String(64), nullable=True),
        sa.Column("voted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("round_id", "user_id", name="uq_scenario_entry_round_user"),
    )
    op.create_index("ix_scenario_entries_round_id", "scenario_entries", ["round_id"])


def downgrade():
    op.drop_index("ix_scenario_entries_round_id", table_name="scenario_entries")
    op.drop_table("scenario_entries")
    op.drop_index("ix_scenario_rounds_phase_deadline", table_name="scenario_rounds")
    op.drop_index("ix_scenario_rounds_session_id", table_name="scenario_rounds")
    op.drop_table("scenario_rounds")
    op.drop_index("ix_scenario_sessions_project_id", table_name="scenario_sessions")
    op.drop_table("scenario_sessions")
