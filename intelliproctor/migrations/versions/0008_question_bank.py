"""The question bank: a file's own ID for each question, its topic and source, whether it is
still drawn, and how a section spreads its draw across topics and difficulties.

Only adds: nullable columns, "active" with a server default (every question is active), and
a unique index on (exam_id, external_id), where questions without an ID (NULL) never clash.

Revision ID: 0008_question_bank
Revises: 0007_id_document_check
Created: 2026-12-22 20:34:56.288946
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0008_question_bank'
down_revision: str | None = '0007_id_document_check'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('questions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('external_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('topic', sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column('source', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('active', sa.Boolean(), server_default=sa.true(), nullable=False))
        batch_op.create_index('ix_questions_exam_external', ['exam_id', 'external_id'], unique=True)

    with op.batch_alter_table('sections', schema=None) as batch_op:
        batch_op.add_column(sa.Column('topic_quotas', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('topic_cap', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('difficulty_mix', sa.JSON(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('sections', schema=None) as batch_op:
        batch_op.drop_column('difficulty_mix')
        batch_op.drop_column('topic_cap')
        batch_op.drop_column('topic_quotas')

    with op.batch_alter_table('questions', schema=None) as batch_op:
        batch_op.drop_index('ix_questions_exam_external')
        batch_op.drop_column('active')
        batch_op.drop_column('source')
        batch_op.drop_column('topic')
        batch_op.drop_column('external_id')

