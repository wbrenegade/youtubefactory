"""Voices: narrator + pace per workspace and topic, and customers' own cloned voices (voice_clones)

Additive only: nullable columns on workspaces and topics, one new table.

Revision ID: 0014_voices
Revises: 0013_topic_style
Create Date: 2026-11-28 16:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0014_voices'
down_revision = '0013_topic_style'
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ('workspaces', 'topics'):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column('voice', sa.String(length=60), nullable=True))
            batch_op.add_column(sa.Column('pace', sa.String(length=12), nullable=True))
    op.create_table(
        'voice_clones',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('sample_asset_id', sa.String(length=36), nullable=False),
        sa.Column('seconds', sa.Float(), nullable=False),
        sa.Column('consent_text', sa.Text(), nullable=False),
        sa.Column('consent_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_voice_clones_workspace_id_workspaces'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_voice_clones')),
    )
    with op.batch_alter_table('voice_clones', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_voice_clones_workspace_id'), ['workspace_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('voice_clones', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_voice_clones_workspace_id'))
    op.drop_table('voice_clones')
    for table in ('topics', 'workspaces'):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column('pace')
            batch_op.drop_column('voice')
