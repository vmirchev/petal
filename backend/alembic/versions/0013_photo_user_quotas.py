"""Index per-user photo quota queries.

Revision ID: 0013_photo_user_quotas
Revises: 0012_minimize_photo_metadata
Create Date: 2026-09-21
"""

from alembic import op

revision = "0013_photo_user_quotas"
down_revision = "0012_minimize_photo_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE INDEX users_photos_user_status_index
        ON users_photos (up_user_id, up_status)""")


def downgrade() -> None:
    op.execute("DROP INDEX users_photos_user_status_index")
