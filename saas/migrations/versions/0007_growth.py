"""Growth: annual billing interval, referral codes

Revision ID: 0007_growth
Revises: 0006_cartoon_studio
Create Date: 2026-11-07 09:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0007_growth'
down_revision = '0006_cartoon_studio'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('subscriptions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('billing_interval', sa.String(length=8), nullable=True))
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.add_column(sa.Column('referral_code', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('referred_by', sa.String(length=36), nullable=True))
        batch_op.create_unique_constraint(batch_op.f('uq_workspaces_referral_code'), ['referral_code'])
        batch_op.create_index(batch_op.f('ix_workspaces_referred_by'), ['referred_by'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('workspaces', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_workspaces_referred_by'))
        batch_op.drop_constraint(batch_op.f('uq_workspaces_referral_code'), type_='unique')
        batch_op.drop_column('referred_by')
        batch_op.drop_column('referral_code')
    with op.batch_alter_table('subscriptions', schema=None) as batch_op:
        batch_op.drop_column('billing_interval')
