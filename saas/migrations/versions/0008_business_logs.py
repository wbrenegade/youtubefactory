"""Transactional source for signup and purchase log files.

Revision ID: 0008_business_logs
Revises: 0007_growth
"""
import sqlalchemy as sa
from alembic import op

revision = "0008_business_logs"
down_revision = "0007_growth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_log_events",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )
    op.create_index(op.f("ix_business_log_events_kind"), "business_log_events", ["kind"])
    op.create_index(op.f("ix_business_log_events_workspace_id"), "business_log_events", ["workspace_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_business_log_events_workspace_id"), table_name="business_log_events")
    op.drop_index(op.f("ix_business_log_events_kind"), table_name="business_log_events")
    op.drop_table("business_log_events")
