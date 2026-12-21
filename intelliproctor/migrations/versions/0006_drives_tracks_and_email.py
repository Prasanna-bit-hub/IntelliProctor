"""Drives with role tracks, sections and question pools, rosters, and result emails.

Adds tables for tracks, their sections, roster entries and the email log, and nullable (or
server-defaulted) columns on exams, questions and sessions. Nothing existing changes: the
exams table is now a drive, and the app gives each exam from version 3 one track and one
section holding its questions when it starts (exams.ensure_structure), so this revision
moves no data. The running version keeps working while a deploy switches over.

Revision ID: 0006_drives_tracks_and_email
Revises: 0005_identity_check
Created: 2026-12-21 09:56:21.686294
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0006_drives_tracks_and_email'
down_revision: str | None = '0005_identity_check'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('tracks',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('exam_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('pass_percent', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['exam_id'], ['exams.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('exam_id', 'name')
    )
    with op.batch_alter_table('tracks', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_tracks_exam_id'), ['exam_id'], unique=False)

    op.create_table('roster_entries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('exam_id', sa.Integer(), nullable=False),
    sa.Column('candidate_id', sa.String(length=64), nullable=False),
    sa.Column('candidate_key', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=True),
    sa.Column('email', sa.String(length=254), nullable=True),
    sa.Column('track_id', sa.Integer(), nullable=True),
    sa.Column('uploaded_at', sa.DateTime(), nullable=False),
    sa.Column('uploaded_by', sa.String(length=255), nullable=True),
    sa.ForeignKeyConstraint(['exam_id'], ['exams.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['track_id'], ['tracks.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('exam_id', 'candidate_key')
    )
    with op.batch_alter_table('roster_entries', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_roster_entries_exam_id'), ['exam_id'], unique=False)

    op.create_table('sections',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('track_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('draw_count', sa.Integer(), nullable=True),
    sa.Column('time_limit_min', sa.Integer(), nullable=True),
    sa.Column('cutoff_percent', sa.Integer(), nullable=True),
    sa.Column('shares_section_id', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['shares_section_id'], ['sections.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['track_id'], ['tracks.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('sections', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_sections_track_id'), ['track_id'], unique=False)

    op.create_table('email_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('to_address', sa.String(length=254), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('provider', sa.String(length=16), nullable=True),
    sa.Column('provider_message_id', sa.String(length=255), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('sent_at', sa.DateTime(), nullable=True),
    sa.Column('created_by', sa.String(length=255), nullable=True),
    sa.Column('data', sa.JSON(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('email_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_email_log_session_id'), ['session_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_email_log_status'), ['status'], unique=False)

    with op.batch_alter_table('exams', schema=None) as batch_op:
        batch_op.add_column(sa.Column('selection_mode', sa.String(length=16), server_default='candidate_picks', nullable=False))
        batch_op.add_column(sa.Column('release_policy', sa.String(length=16), server_default='manual', nullable=False))

    with op.batch_alter_table('questions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('section_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('kind', sa.String(length=8), server_default='single', nullable=False))
        batch_op.add_column(sa.Column('correct_options', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('partial_marks', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('difficulty', sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column('tags', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('explanation', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('image', sa.String(length=255), nullable=True))
        batch_op.create_index(batch_op.f('ix_questions_section_id'), ['section_id'], unique=False)
        batch_op.create_foreign_key('questions_section_id_fkey', 'sections', ['section_id'], ['id'], ondelete='CASCADE')

    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('track_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('track_name', sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column('email', sa.String(length=254), nullable=True))
        batch_op.add_column(sa.Column('candidate_key', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('section_results', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('section_clock', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('results_released_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('results_released_by', sa.String(length=255), nullable=True))
        batch_op.create_index('ix_sessions_exam_candidate', ['exam_id', 'candidate_key'], unique=False)
        batch_op.create_index(batch_op.f('ix_sessions_track_id'), ['track_id'], unique=False)
        batch_op.create_foreign_key('sessions_track_id_fkey', 'tracks', ['track_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_constraint('sessions_track_id_fkey', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_sessions_track_id'))
        batch_op.drop_index('ix_sessions_exam_candidate')
        batch_op.drop_column('results_released_by')
        batch_op.drop_column('results_released_at')
        batch_op.drop_column('section_clock')
        batch_op.drop_column('section_results')
        batch_op.drop_column('candidate_key')
        batch_op.drop_column('email')
        batch_op.drop_column('track_name')
        batch_op.drop_column('track_id')

    with op.batch_alter_table('questions', schema=None) as batch_op:
        batch_op.drop_constraint('questions_section_id_fkey', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_questions_section_id'))
        batch_op.drop_column('image')
        batch_op.drop_column('explanation')
        batch_op.drop_column('tags')
        batch_op.drop_column('difficulty')
        batch_op.drop_column('partial_marks')
        batch_op.drop_column('correct_options')
        batch_op.drop_column('kind')
        batch_op.drop_column('section_id')

    with op.batch_alter_table('exams', schema=None) as batch_op:
        batch_op.drop_column('release_policy')
        batch_op.drop_column('selection_mode')

    with op.batch_alter_table('email_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_email_log_status'))
        batch_op.drop_index(batch_op.f('ix_email_log_session_id'))

    op.drop_table('email_log')
    with op.batch_alter_table('sections', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_sections_track_id'))

    op.drop_table('sections')
    with op.batch_alter_table('roster_entries', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_roster_entries_exam_id'))

    op.drop_table('roster_entries')
    with op.batch_alter_table('tracks', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_tracks_exam_id'))

    op.drop_table('tracks')
