"""Attempts and who may check in: each session's attempt number and the one before it, the
drive's attempts allowed and Roster only, and reviewers' blocks and extra attempts.

Adds one table, columns with server defaults (one attempt, not roster only) and nullable
ones. Old sessions are numbered at start-up (access.number_old_sessions).

Revision ID: 0009_attempts_and_access
Revises: 0008_question_bank
Created: 2026-12-23 10:36:45.011316
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0009_attempts_and_access'
down_revision: str | None = '0008_question_bank'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('candidate_access',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('exam_id', sa.Integer(), nullable=True),
    sa.Column('candidate_key', sa.String(length=64), nullable=False),
    sa.Column('candidate_id', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('extra_attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('by', sa.String(length=255), nullable=True),
    sa.Column('at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['exam_id'], ['exams.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('exam_id', 'candidate_key')
    )
    with op.batch_alter_table('candidate_access', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_candidate_access_candidate_key'), ['candidate_key'], unique=False)
        batch_op.create_index(batch_op.f('ix_candidate_access_exam_id'), ['exam_id'], unique=False)

    with op.batch_alter_table('exams', schema=None) as batch_op:
        batch_op.add_column(sa.Column('attempts_allowed', sa.Integer(), server_default=sa.text('1'), nullable=False))
        batch_op.add_column(sa.Column('roster_only', sa.Boolean(), server_default=sa.false(), nullable=False))

    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('attempt_no', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('previous_session_id', sa.String(length=36), nullable=True))
        batch_op.create_foreign_key('sessions_previous_session_id_fkey', 'sessions', ['previous_session_id'], ['id'], ondelete='SET NULL')



def downgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_constraint('sessions_previous_session_id_fkey', type_='foreignkey')
        batch_op.drop_column('previous_session_id')
        batch_op.drop_column('attempt_no')

    with op.batch_alter_table('exams', schema=None) as batch_op:
        batch_op.drop_column('roster_only')
        batch_op.drop_column('attempts_allowed')

    with op.batch_alter_table('candidate_access', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_candidate_access_exam_id'))
        batch_op.drop_index(batch_op.f('ix_candidate_access_candidate_key'))

    op.drop_table('candidate_access')
