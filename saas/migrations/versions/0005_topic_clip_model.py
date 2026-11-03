"""topic clip model (Creator/Pro): which image-to-video model animates a topic's AI stills

Revision ID: 0005_topic_clip_model
Revises: 0004_characters
Create Date: 2026-11-02 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0005_topic_clip_model'
down_revision = '0004_characters'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('clip_model', sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_column('clip_model')
