"""Settle original uploads and preserve older in-flight thumbnail claims.

Revision ID: 0018_photo_upload_settling
Revises: 0017_photo_deletion_tombstones
"""

from alembic import op

revision = "0018_photo_upload_settling"
down_revision = "0017_photo_deletion_tombstones"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE photo_deletion_jobs ADD COLUMN pdj_upload_settle_until TIMESTAMPTZ")
    # A job created by the prior version may overlap an original PUT. Give it
    # the full settling window because the earlier status was not recorded.
    op.execute("""
        UPDATE photo_deletion_jobs
        SET pdj_upload_settle_until = CURRENT_TIMESTAMP + INTERVAL '1 hour'
    """)
    # An older thumbnail worker may still be writing during a rolling deploy.
    op.execute("""
        INSERT INTO photo_thumbnail_attempts (pta_id, pta_photo_id, pta_started_at)
        SELECT gen_random_uuid(), up_id, up_processing_started_at
        FROM users_photos
        WHERE up_status = 'deleting' AND up_processing_started_at IS NOT NULL
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE photo_deletion_jobs DROP COLUMN pdj_upload_settle_until")
