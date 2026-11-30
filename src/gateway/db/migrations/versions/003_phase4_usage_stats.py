"""Phase 4: Add usage_stats table for anonymous opt-in statistics.

Revision ID: 003_phase4
Revises: 002_phase3_admin_webhooks
Create Date: 2026-11-29

Privacy note: This table stores only anonymous counts. No symbols, amounts,
prices, agent identifiers, or exchange keys are stored. Collection is OFF
by default and requires explicit opt-in via USAGE_STATS_ENABLED=true.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "003_phase4"
down_revision: str | None = "002_phase3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "usage_stats",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("orders_checked", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("orders_allowed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("orders_denied", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("orders_pending_approval", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("denial_counts_by_code", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("policy_unavailable_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("exchange_error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("approvals_approved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("approvals_denied", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("approvals_expired", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("kill_switch_engaged_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "period_end",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_usage_stats_period",
        "usage_stats",
        ["period_start", "period_end"],
    )


def downgrade() -> None:
    op.drop_index("ix_usage_stats_period", table_name="usage_stats")
    op.drop_table("usage_stats")
