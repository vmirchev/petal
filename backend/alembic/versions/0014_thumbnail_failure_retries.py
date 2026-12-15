"""Retry thumbnail failures and retain terminal failure state.

Revision ID: 0014_thumbnail_failure_retries
Revises: 0013_photo_user_quotas
Create Date: 2026-09-21
"""

from alembic import op

revision = "0014_thumbnail_failure_retries"
down_revision = "0013_photo_user_quotas"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users_photos ADD COLUMN up_thumbnail_attempts INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_thumbnail_next_attempt_at TIMESTAMPTZ")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_thumbnail_last_error TEXT")
    op.execute("UPDATE users_photos SET up_thumbnail_next_attempt_at = CURRENT_TIMESTAMP WHERE up_status = 'pending'")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'pending', 'processing', 'uploaded', 'completed', 'failed', 'deleted', 'deleting', 'thumbnail_failed'))""")
    op.execute("""CREATE INDEX users_photos_thumbnail_retry_index
        ON users_photos (up_thumbnail_next_attempt_at, up_created_at, up_id)
        WHERE up_status = 'pending'""")


def downgrade() -> None:
    op.execute("DROP INDEX users_photos_thumbnail_retry_index")
    op.execute("UPDATE users_photos SET up_status = 'failed' WHERE up_status = 'thumbnail_failed'")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'pending', 'processing', 'uploaded', 'completed', 'failed', 'deleted', 'deleting'))""")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_thumbnail_last_error")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_thumbnail_next_attempt_at")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_thumbnail_attempts")
