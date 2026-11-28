"""Topic style: the look (themes/<id>.json) a customer picked for a video; NULL = FaceFree switches looks automatically

Additive only: one nullable column on topics.

Revision ID: 0013_topic_style
Revises: 0012_series
Create Date: 2026-11-27 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0013_topic_style'
down_revision = '0012_series'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('style', sa.String(length=40), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_column('style')
