"""Add thumbnail processing state and metadata.

Revision ID: 0004_photo_thumbnails
Revises: 0003_photo_upload_idempotency
Create Date: 2026-09-14
"""

from alembic import op

revision = "0004_photo_thumbnails"
down_revision = "0003_photo_upload_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users_photos ADD COLUMN up_thumbnail_object_key VARCHAR(512)")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_processing_started_at TIMESTAMPTZ")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'pending', 'processing', 'uploaded', 'completed', 'failed', 'deleted'))""")
    op.execute("""CREATE INDEX users_photos_thumbnail_queue_index
        ON users_photos (up_created_at, up_id)
        WHERE up_status IN ('pending', 'processing')""")
    # Existing originals predate the thumbnail pipeline; queue them for backfill.
    op.execute("""UPDATE users_photos SET up_status = 'pending'
        WHERE up_status = 'uploaded' AND up_thumbnail_object_key IS NULL""")


def downgrade() -> None:
    op.execute("DROP INDEX users_photos_thumbnail_queue_index")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'uploaded', 'processing', 'completed', 'failed', 'deleted'))""")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_processing_started_at")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_thumbnail_object_key")
