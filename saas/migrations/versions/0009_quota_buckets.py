"""YouTube Data API granular quota (June 2026): per-bucket quota windows and upload reservations

Additive only. api_usage rows recorded under the old single-pool model are not touched.

Revision ID: 0009_quota_buckets
Revises: 0008_business_logs
Create Date: 2026-11-08 12:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0009_quota_buckets'
down_revision = '0008_business_logs'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('quota_windows',
    sa.Column('day', sa.String(length=10), nullable=False),
    sa.Column('bucket', sa.String(length=24), nullable=False),
    sa.Column('lock_version', sa.Integer(), nullable=False),
    sa.Column('exhausted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('exhausted_reason', sa.String(length=120), nullable=True),
    sa.PrimaryKeyConstraint('day', 'bucket', name=op.f('pk_quota_windows'))
    )
    op.create_table('quota_reservations',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('day', sa.String(length=10), nullable=False),
    sa.Column('purpose', sa.String(length=64), nullable=False),
    sa.Column('upload_calls', sa.Integer(), nullable=False),
    sa.Column('general_units', sa.Integer(), nullable=False),
    sa.Column('search_calls', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('settled_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_quota_reservations'))
    )
    with op.batch_alter_table('quota_reservations', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_quota_reservations_day'), ['day'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('quota_reservations', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_quota_reservations_day'))
    op.drop_table('quota_reservations')
    op.drop_table('quota_windows')
