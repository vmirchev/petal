"""Remove original filenames to minimize retained photo metadata.

Revision ID: 0012_minimize_photo_metadata
Revises: 0011_encrypt_payloads
Create Date: 2026-09-21
"""

from alembic import op

revision = "0012_minimize_photo_metadata"
down_revision = "0011_encrypt_payloads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A client-supplied filename can itself contain personal data and is not
    # required for validation, storage, display, processing, or deletion.
    op.execute("ALTER TABLE users_photos DROP COLUMN up_original_filename")


def downgrade() -> None:
    # Removed filenames cannot be restored; this only restores the old schema.
    op.execute("ALTER TABLE users_photos ADD COLUMN up_original_filename VARCHAR(255)")
