"""Add a durable, retryable queue for irreversible photo deletion.

Revision ID: 0005_photo_deletion_queue
Revises: 0004_photo_thumbnails
Create Date: 2026-09-16
"""

from alembic import op

revision = "0005_photo_deletion_queue"
down_revision = "0004_photo_thumbnails"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users_photos ADD COLUMN up_deletion_started_at TIMESTAMPTZ")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_deletion_attempts INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_deletion_next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'pending', 'processing', 'uploaded', 'completed', 'failed', 'deleted', 'deleting'))""")
    op.execute("""CREATE INDEX users_photos_deletion_queue_index
        ON users_photos (up_deletion_next_attempt_at, up_id)
        WHERE up_status = 'deleting'""")


def downgrade() -> None:
    op.execute("DROP INDEX users_photos_deletion_queue_index")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'pending', 'processing', 'uploaded', 'completed', 'failed', 'deleted'))""")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_deletion_next_attempt_at")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_deletion_attempts")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_deletion_started_at")
