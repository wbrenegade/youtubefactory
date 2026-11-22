"""Video library: customers archive videos and sort them into folders

Additive only: two nullable columns on videos.

Revision ID: 0010_video_library
Revises: 0009_quota_buckets
Create Date: 2026-11-21 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0010_video_library'
down_revision = '0009_quota_buckets'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('videos', schema=None) as batch_op:
        batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('folder', sa.String(length=60), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('videos', schema=None) as batch_op:
        batch_op.drop_column('folder')
        batch_op.drop_column('archived_at')
