"""Warnings, auto-end and emergency resume.

Adds the session log (warnings, auto-ends, requests and decisions) and the resume request
tables, and columns on sessions for the warning ladder, why it ended and paused time. The
counters have a server default of 0, so existing rows get a value at once. Nothing existing
is changed.

Revision ID: 0004_warnings_and_resume
Revises: 0003_outcome_overrides
Created: 2026-12-20 19:14:12.115454
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0004_warnings_and_resume'
down_revision: str | None = '0003_outcome_overrides'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('resume_requests',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('requested_at', sa.DateTime(), nullable=False),
    sa.Column('reason', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('score', sa.Integer(), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decided_by', sa.String(length=255), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('resume_requests', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_resume_requests_session_id'), ['session_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_resume_requests_status'), ['status'], unique=False)

    op.create_table('session_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('at', sa.DateTime(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('actor', sa.String(length=255), nullable=False),
    sa.Column('score', sa.Integer(), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('data', sa.JSON(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('session_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_session_log_session_id'), ['session_id'], unique=False)

    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('end_reason', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('warning_level', sa.Integer(), server_default=sa.text('0'), nullable=False))
        batch_op.add_column(sa.Column('final_warning_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('final_warning_score', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('final_warning_ack_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('resume_count', sa.Integer(), server_default=sa.text('0'), nullable=False))
        batch_op.add_column(sa.Column('paused_since', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('paused_seconds', sa.Integer(), server_default=sa.text('0'), nullable=False))



def downgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_column('paused_seconds')
        batch_op.drop_column('paused_since')
        batch_op.drop_column('resume_count')
        batch_op.drop_column('final_warning_ack_at')
        batch_op.drop_column('final_warning_score')
        batch_op.drop_column('final_warning_at')
        batch_op.drop_column('warning_level')
        batch_op.drop_column('end_reason')

    with op.batch_alter_table('session_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_session_log_session_id'))

    op.drop_table('session_log')
    with op.batch_alter_table('resume_requests', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_resume_requests_status'))
        batch_op.drop_index(batch_op.f('ix_resume_requests_session_id'))

    op.drop_table('resume_requests')
