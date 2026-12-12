"""Background music: the bed a topic asks for, and the workspace default (scripts/youtube_factory/music.py)

Additive only: one nullable column on topics, one on workspaces. NULL = "auto" (picked by video type).

Revision ID: 0016_music
Revises: 0015_formats_footage
Create Date: 2026-12-11 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0016_music'
down_revision = '0015_formats_footage'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('music', sa.String(length=16), nullable=True))
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.add_column(sa.Column('music', sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.drop_column('music')
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_column('music')
