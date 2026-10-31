"""characters (Pro): recurring AI characters with a reference image, chosen per topic

Revision ID: 0004_characters
Revises: 0003_publishing_email_quota
Create Date: 2026-10-30 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0004_characters'
down_revision = '0003_publishing_email_quota'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('characters',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('workspace_id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('style', sa.String(length=32), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('reference_asset_id', sa.String(length=36), nullable=True),
    sa.Column('job_id', sa.String(length=36), nullable=True),
    sa.Column('message', sa.String(length=300), nullable=True),
    sa.Column('created_by', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_characters_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_characters'))
    )
    with op.batch_alter_table('characters', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_characters_workspace_id'), ['workspace_id'], unique=False)

    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.add_column(sa.Column('character_id', sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(batch_op.f('fk_topics_character_id_characters'), 'characters', ['character_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    with op.batch_alter_table('topics', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('fk_topics_character_id_characters'), type_='foreignkey')
        batch_op.drop_column('character_id')
    with op.batch_alter_table('characters', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_characters_workspace_id'))
    op.drop_table('characters')
