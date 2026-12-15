"""Make photo uploads idempotent.

Revision ID: 0003_photo_upload_idempotency
Revises: 0002_users_photos
Create Date: 2026-09-14
"""

from alembic import op

revision = "0003_photo_upload_idempotency"
down_revision = "0002_users_photos"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users_photos ADD COLUMN up_idempotency_key VARCHAR(128)")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_content_sha256 VARCHAR(64)")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploading', 'uploaded', 'processing', 'completed', 'failed', 'deleted'))""")
    op.execute("""CREATE UNIQUE INDEX users_photos_user_idempotency_key_unique
        ON users_photos (up_user_id, up_idempotency_key)
        WHERE up_idempotency_key IS NOT NULL""")


def downgrade() -> None:
    op.execute("DROP INDEX users_photos_user_idempotency_key_unique")
    op.execute("ALTER TABLE users_photos DROP CONSTRAINT users_photos_status_check")
    op.execute("""ALTER TABLE users_photos ADD CONSTRAINT users_photos_status_check
        CHECK (up_status IN ('uploaded', 'processing', 'completed', 'failed', 'deleted'))""")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_content_sha256")
    op.execute("ALTER TABLE users_photos DROP COLUMN up_idempotency_key")
