"""Add user photo metadata for R2-backed uploads.

Revision ID: 0002_users_photos
Revises: 0001_initial
Create Date: 2026-09-13
"""

from alembic import op

revision = "0002_users_photos"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE users_photos (
            up_id BIGSERIAL PRIMARY KEY,
            up_user_id BIGINT NOT NULL REFERENCES users(u_id) ON DELETE CASCADE,
            up_object_key VARCHAR(512) NOT NULL UNIQUE,
            up_original_filename VARCHAR(255),
            up_content_type VARCHAR(64) NOT NULL,
            up_size_bytes BIGINT NOT NULL CHECK (up_size_bytes > 0),
            up_width INTEGER NOT NULL CHECK (up_width > 0),
            up_height INTEGER NOT NULL CHECK (up_height > 0),
            up_status VARCHAR(32) NOT NULL DEFAULT 'uploaded',
            up_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT users_photos_status_check CHECK (up_status IN ('uploaded', 'processing', 'completed', 'failed', 'deleted'))
        )
    """)
    op.execute("""CREATE INDEX users_photos_user_created_index
        ON users_photos (up_user_id, up_created_at DESC)""")


def downgrade() -> None:
    op.execute("DROP TABLE users_photos")
