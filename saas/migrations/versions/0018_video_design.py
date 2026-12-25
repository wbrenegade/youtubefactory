"""Custom video designs (scripts/youtube_factory/core/design.py)

Additive only: topics.design (the colours, fonts and layout picked for one video; NULL = the look as it is) and workspaces.designs
({"saved": [{"id", "name", "style", "design"}], "defaultId"}; NULL = none saved).

Revision ID: 0018_video_design
Revises: 0017_user_clips
Create Date: 2026-12-24 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0018_video_design'
down_revision = '0017_user_clips'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('design', sa.JSON(), nullable=True))
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.add_column(sa.Column('designs', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.drop_column('designs')
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_column('design')
