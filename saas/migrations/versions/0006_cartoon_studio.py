"""Cartoon Studio add-on: workspace add-ons (own Stripe subscription), cartoon shows and episodes

Revision ID: 0006_cartoon_studio
Revises: 0005_topic_clip_model
Create Date: 2026-11-06 21:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0006_cartoon_studio'
down_revision = '0005_topic_clip_model'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('workspace_addons',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('workspace_id', sa.String(length=36), nullable=False),
    sa.Column('addon_key', sa.String(length=32), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('stripe_subscription_id', sa.String(length=64), nullable=True),
    sa.Column('current_period_start', sa.DateTime(timezone=True), nullable=True),
    sa.Column('current_period_end', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancel_at_period_end', sa.Boolean(), nullable=False),
    sa.Column('granted', sa.Boolean(), nullable=False),
    sa.Column('status_changed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_event_created', sa.Integer(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_workspace_addons_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workspace_addons')),
    sa.UniqueConstraint('stripe_subscription_id', name=op.f('uq_workspace_addons_stripe_subscription_id')),
    sa.UniqueConstraint('workspace_id', 'addon_key', name='uq_workspace_addons_workspace_key')
    )
    with op.batch_alter_table('workspace_addons', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_workspace_addons_workspace_id'), ['workspace_id'], unique=False)

    op.create_table('cartoon_shows',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('workspace_id', sa.String(length=36), nullable=False),
    sa.Column('title', sa.String(length=100), nullable=False),
    sa.Column('bible', sa.JSON(), nullable=False),
    sa.Column('created_by', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_cartoon_shows_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_cartoon_shows'))
    )
    with op.batch_alter_table('cartoon_shows', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_cartoon_shows_workspace_id'), ['workspace_id'], unique=False)

    op.create_table('cartoon_episodes',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('workspace_id', sa.String(length=36), nullable=False),
    sa.Column('show_id', sa.String(length=36), nullable=False),
    sa.Column('video_id', sa.String(length=36), nullable=True),
    sa.Column('job_id', sa.String(length=36), nullable=True),
    sa.Column('title', sa.String(length=120), nullable=True),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('scenes_text', sa.Text(), nullable=True),
    sa.Column('length', sa.String(length=16), nullable=False),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['show_id'], ['cartoon_shows.id'], name=op.f('fk_cartoon_episodes_show_id_cartoon_shows'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_cartoon_episodes_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_cartoon_episodes'))
    )
    with op.batch_alter_table('cartoon_episodes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_cartoon_episodes_show_id'), ['show_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_cartoon_episodes_workspace_id'), ['workspace_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('cartoon_episodes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_cartoon_episodes_workspace_id'))
        batch_op.drop_index(batch_op.f('ix_cartoon_episodes_show_id'))
    op.drop_table('cartoon_episodes')
    with op.batch_alter_table('cartoon_shows', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_cartoon_shows_workspace_id'))
    op.drop_table('cartoon_shows')
    with op.batch_alter_table('workspace_addons', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_workspace_addons_workspace_id'))
    op.drop_table('workspace_addons')
