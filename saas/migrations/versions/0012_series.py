"""Series: a run of videos on one theme, made and posted on a schedule

Additive only: a nullable JSON column on automation_profiles (the series settings; NULL = a plain schedule) and two nullable
columns on topics linking a planned episode to its series.

Revision ID: 0012_series
Revises: 0011_notifications_cleared
Create Date: 2026-11-26 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0012_series'
down_revision = '0011_notifications_cleared'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('automation_profiles', schema=None) as batch_op:
        batch_op.add_column(sa.Column('series', sa.JSON(), nullable=True))
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('series_id', sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column('episode', sa.Integer(), nullable=True))
        batch_op.create_index('ix_topics_series_id', ['series_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_index('ix_topics_series_id')
        batch_op.drop_column('episode')
        batch_op.drop_column('series_id')
    with op.batch_alter_table('automation_profiles', schema=None) as batch_op:
        batch_op.drop_column('series')
