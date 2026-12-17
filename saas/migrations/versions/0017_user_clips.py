"""The customer's own clips in normal videos (scripts/youtube_factory/user_clips.py)

Additive only: topics.clip_source ("both" | "mine"; NULL = FaceFree picks) and footage_clips.label (what a clip shows).

Revision ID: 0017_user_clips
Revises: 0016_music
Create Date: 2026-12-17 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0017_user_clips'
down_revision = '0016_music'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('clip_source', sa.String(length=8), nullable=True))
    with op.batch_alter_table('footage_clips', schema=None) as batch_op:
        batch_op.add_column(sa.Column('label', sa.String(length=120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('footage_clips', schema=None) as batch_op:
        batch_op.drop_column('label')
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_column('clip_source')
