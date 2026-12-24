"""Outcome overrides, and who overrode a verdict.

The outcome itself is calculated (outcome.session_outcome); only a reviewer's override, note,
time and email are stored. Nullable columns only, so version 2 keeps running meanwhile.

Revision ID: 0003_outcome_overrides
Revises: 0002_exams
Created: 2026-12-20 15:15:50.875714
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0003_outcome_overrides'
down_revision: str | None = '0002_exams'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('overridden_by', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('outcome_override', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('outcome_note', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('outcome_overridden_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('outcome_overridden_by', sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_column('outcome_overridden_by')
        batch_op.drop_column('outcome_overridden_at')
        batch_op.drop_column('outcome_note')
        batch_op.drop_column('outcome_override')
        batch_op.drop_column('overridden_by')
