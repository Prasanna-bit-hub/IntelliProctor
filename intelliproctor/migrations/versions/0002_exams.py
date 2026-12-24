"""Exams, questions and grading.

Adds the exam and question tables, and nullable columns on sessions for the candidate's
paper, the exam settings it started with and its marks. Nothing existing is changed.

Revision ID: 0002_exams
Revises: 0001_v2
Created: 2026-12-20 14:45:15.647230
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0002_exams'
down_revision: str | None = '0001_v2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('exams',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('duration_min', sa.Integer(), nullable=False),
    sa.Column('pass_percent', sa.Integer(), nullable=False),
    sa.Column('eligibility_min_integrity', sa.Integer(), nullable=False),
    sa.Column('auto_end_below', sa.Integer(), nullable=False),
    sa.Column('max_resumes', sa.Integer(), nullable=False),
    sa.Column('shuffle_questions', sa.Boolean(), nullable=False),
    sa.Column('shuffle_options', sa.Boolean(), nullable=False),
    sa.Column('show_result_to_candidate', sa.Boolean(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code')
    )
    op.create_table('questions',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('exam_id', sa.Integer(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('options', sa.JSON(), nullable=False),
    sa.Column('correct_index', sa.Integer(), nullable=False),
    sa.Column('marks', sa.Numeric(precision=6, scale=2), nullable=False),
    sa.Column('negative_marks', sa.Numeric(precision=6, scale=2), nullable=False),
    sa.ForeignKeyConstraint(['exam_id'], ['exams.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('questions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_questions_exam_id'), ['exam_id'], unique=False)

    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('exam_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('paper', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('policy', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('marks_awarded', sa.Numeric(precision=8, scale=2), nullable=True))
        batch_op.add_column(sa.Column('marks_total', sa.Numeric(precision=8, scale=2), nullable=True))
        batch_op.add_column(sa.Column('percent', sa.Numeric(precision=5, scale=1), nullable=True))
        batch_op.add_column(sa.Column('passed', sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column('graded_at', sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_sessions_exam_id'), ['exam_id'], unique=False)
        batch_op.create_foreign_key('sessions_exam_id_fkey', 'exams', ['exam_id'], ['id'], ondelete='SET NULL')



def downgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_constraint('sessions_exam_id_fkey', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_sessions_exam_id'))
        batch_op.drop_column('graded_at')
        batch_op.drop_column('passed')
        batch_op.drop_column('percent')
        batch_op.drop_column('marks_total')
        batch_op.drop_column('marks_awarded')
        batch_op.drop_column('policy')
        batch_op.drop_column('paper')
        batch_op.drop_column('exam_id')

    with op.batch_alter_table('questions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_questions_exam_id'))

    op.drop_table('questions')
    op.drop_table('exams')
