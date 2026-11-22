"""Updates box: customers clear their notifications

Additive only: one nullable column on notifications. Cleared rows stay so their dedupe keys still stop repeats.

Revision ID: 0011_notifications_cleared
Revises: 0010_video_library
Create Date: 2026-11-22 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0011_notifications_cleared'
down_revision = '0010_video_library'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('notifications', schema=None) as batch_op:
        batch_op.add_column(sa.Column('cleared_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('notifications', schema=None) as batch_op:
        batch_op.drop_column('cleared_at')
