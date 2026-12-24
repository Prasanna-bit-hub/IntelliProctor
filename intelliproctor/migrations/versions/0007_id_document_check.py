"""The ID document check: each session's verification, and the drive settings for it.

Adds one table, and columns with server defaults: drives that exist already keep the check
off (id_check false) until an admin turns it on. Nothing is dropped or changed.

Revision ID: 0007_id_document_check
Revises: 0006_drives_tracks_and_email
Created: 2026-12-21 20:09:55.949905
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0007_id_document_check'
down_revision: str | None = '0006_drives_tracks_and_email'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('id_verifications',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('document', sa.String(length=24), nullable=True),
    sa.Column('masked_confirmed', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('state', sa.String(length=16), nullable=False),
    sa.Column('band', sa.String(length=12), nullable=True),
    sa.Column('similarity', sa.Float(), nullable=True),
    sa.Column('together_similarity', sa.Float(), nullable=True),
    sa.Column('tries', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('why', sa.String(length=24), nullable=True),
    sa.Column('ask', sa.String(length=24), nullable=True),
    sa.Column('card_photo', sa.String(length=255), nullable=True),
    sa.Column('together_photo', sa.String(length=255), nullable=True),
    sa.Column('pending_card', sa.String(length=255), nullable=True),
    sa.Column('pending_together', sa.String(length=255), nullable=True),
    sa.Column('card_embedding', sa.JSON(), nullable=True),
    sa.Column('submitted_at', sa.DateTime(), nullable=True),
    sa.Column('held_at', sa.DateTime(), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decided_by', sa.String(length=255), nullable=True),
    sa.Column('decision_note', sa.Text(), nullable=True),
    sa.Column('images_deleted_at', sa.DateTime(), nullable=True),
    sa.Column('images_deleted_reason', sa.String(length=24), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('session_id')
    )
    with op.batch_alter_table('id_verifications', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_id_verifications_state'), ['state'], unique=False)

    with op.batch_alter_table('exams', schema=None) as batch_op:
        batch_op.add_column(sa.Column('id_check', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('id_documents', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('id_policy', sa.String(length=24), server_default='hold_for_approval', nullable=False))
        batch_op.add_column(sa.Column('id_approval_timeout_min', sa.Integer(), server_default=sa.text('10'), nullable=False))



def downgrade() -> None:
    with op.batch_alter_table('exams', schema=None) as batch_op:
        batch_op.drop_column('id_approval_timeout_min')
        batch_op.drop_column('id_policy')
        batch_op.drop_column('id_documents')
        batch_op.drop_column('id_check')

    with op.batch_alter_table('id_verifications', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_id_verifications_state'))

    op.drop_table('id_verifications')
