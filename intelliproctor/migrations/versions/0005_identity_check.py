"""Identity check.

Adds the identity checks made during the exam (similarities only), the roster photos admins
upload per candidate ID, and columns on sessions for the check-in reference, liveness, the
check-in and ID card photos and the mismatch count. Every new column allows NULL or has a
server default, so the running version keeps working while a deploy switches over.

Revision ID: 0005_identity_check
Revises: 0004_warnings_and_resume
Created: 2026-12-20 20:33:21.111073
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0005_identity_check'
down_revision: str | None = '0004_warnings_and_resume'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('roster_photos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('exam_id', sa.Integer(), nullable=False),
    sa.Column('candidate_id', sa.String(length=64), nullable=False),
    sa.Column('candidate_key', sa.String(length=64), nullable=False),
    sa.Column('photo', sa.String(length=255), nullable=False),
    sa.Column('embedding', sa.JSON(), nullable=False),
    sa.Column('uploaded_at', sa.DateTime(), nullable=False),
    sa.Column('uploaded_by', sa.String(length=255), nullable=True),
    sa.ForeignKeyConstraint(['exam_id'], ['exams.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('exam_id', 'candidate_key')
    )
    with op.batch_alter_table('roster_photos', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_roster_photos_exam_id'), ['exam_id'], unique=False)

    op.create_table('identity_checks',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('at', sa.DateTime(), nullable=False),
    sa.Column('trigger', sa.String(length=16), nullable=False),
    sa.Column('result', sa.String(length=16), nullable=False),
    sa.Column('similarity', sa.Float(), nullable=True),
    sa.Column('yaw', sa.Float(), nullable=True),
    sa.Column('face_width', sa.Float(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('identity_checks', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_identity_checks_session_id'), ['session_id'], unique=False)

    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('face_reference', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('identity_enrolled_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('liveness', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('checkin_photo', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('id_card_photo', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('roster_similarity', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('identity_failures', sa.Integer(), server_default=sa.text('0'), nullable=False))
        batch_op.add_column(sa.Column('identity_event_id', sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column('identity_purged_at', sa.DateTime(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_column('identity_purged_at')
        batch_op.drop_column('identity_event_id')
        batch_op.drop_column('identity_failures')
        batch_op.drop_column('roster_similarity')
        batch_op.drop_column('id_card_photo')
        batch_op.drop_column('checkin_photo')
        batch_op.drop_column('liveness')
        batch_op.drop_column('identity_enrolled_at')
        batch_op.drop_column('face_reference')

    with op.batch_alter_table('identity_checks', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_identity_checks_session_id'))

    op.drop_table('identity_checks')
    with op.batch_alter_table('roster_photos', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_roster_photos_exam_id'))

    op.drop_table('roster_photos')
