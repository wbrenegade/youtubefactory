"""Video formats per topic (explainer / list / news / story / commentary) and customers' uploaded footage (footage_clips)

Additive only: one nullable column on topics, one new table.

Revision ID: 0015_formats_footage
Revises: 0014_voices
Create Date: 2026-11-28 20:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0015_formats_footage'
down_revision = '0014_voices'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('format', sa.String(length=16), nullable=True))
    op.create_table(
        'footage_clips',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('topic_id', sa.String(length=36), nullable=True),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('asset_id', sa.String(length=36), nullable=True),
        sa.Column('seconds', sa.Float(), nullable=False),
        sa.Column('width', sa.Integer(), nullable=True),
        sa.Column('height', sa.Integer(), nullable=True),
        sa.Column('has_audio', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='uploading'),
        sa.Column('storage_key', sa.String(length=400), nullable=False),
        sa.Column('content_type', sa.String(length=80), nullable=False),
        sa.Column('size_bytes', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('upload_id', sa.String(length=400), nullable=True),
        sa.Column('parts', sa.JSON(), nullable=True),
        sa.Column('consent_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_footage_clips_workspace_id_workspaces'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_footage_clips')),
    )
    with op.batch_alter_table('footage_clips', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_footage_clips_workspace_id'), ['workspace_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_footage_clips_topic_id'), ['topic_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('footage_clips', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_footage_clips_topic_id'))
        batch_op.drop_index(batch_op.f('ix_footage_clips_workspace_id'))
    op.drop_table('footage_clips')
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_column('format')
