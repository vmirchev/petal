"""Keep deletion work after the photo row is removed.

Revision ID: 0017_photo_deletion_tombstones
Revises: 0016_energy_unknown_detection
"""

from alembic import op

revision = "0017_photo_deletion_tombstones"
down_revision = "0016_energy_unknown_detection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE photo_deletion_jobs (
            pdj_photo_id BIGINT PRIMARY KEY,
            pdj_original_key VARCHAR(512) NOT NULL,
            pdj_thumbnail_key VARCHAR(512) NOT NULL,
            pdj_recorded_thumbnail_key VARCHAR(512),
            pdj_phase VARCHAR(16) NOT NULL DEFAULT 'delete'
                CHECK (pdj_phase IN ('delete', 'verify')),
            pdj_attempts INTEGER NOT NULL DEFAULT 0,
            pdj_next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            pdj_started_at TIMESTAMPTZ,
            pdj_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""
        CREATE INDEX photo_deletion_jobs_due_idx
        ON photo_deletion_jobs (pdj_next_attempt_at, pdj_photo_id)
    """)
    op.execute("""
        CREATE TABLE photo_thumbnail_attempts (
            pta_id UUID PRIMARY KEY,
            pta_photo_id BIGINT NOT NULL,
            pta_started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("CREATE INDEX photo_thumbnail_attempts_photo_idx ON photo_thumbnail_attempts (pta_photo_id, pta_started_at)")
    op.execute("ALTER TABLE users_photos ADD COLUMN up_thumbnail_claim_id UUID")
    # Preserve deletions queued before this migration is deployed.
    op.execute("""
        INSERT INTO photo_deletion_jobs
            (pdj_photo_id, pdj_original_key, pdj_thumbnail_key,
             pdj_recorded_thumbnail_key, pdj_attempts, pdj_next_attempt_at)
        SELECT up_id, up_object_key,
               regexp_replace(up_object_key, '\\.[^.]+$', '') || '.thumbnail.webp',
               up_thumbnail_object_key,
               up_deletion_attempts, up_deletion_next_attempt_at
        FROM users_photos WHERE up_status = 'deleting'
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE users_photos DROP COLUMN up_thumbnail_claim_id")
    op.execute("DROP TABLE photo_thumbnail_attempts")
    op.execute("DROP TABLE photo_deletion_jobs")
