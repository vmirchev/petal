"""Durable classification work and versioned photo results.

Revision ID: 0015_photo_classification
Revises: 0014_thumbnail_failure_retries
"""

from alembic import op

revision = "0015_photo_classification"
down_revision = "0014_thumbnail_failure_retries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE classification_jobs (
            cj_photo_id BIGINT PRIMARY KEY REFERENCES users_photos(up_id) ON DELETE CASCADE,
            cj_status VARCHAR(16) NOT NULL DEFAULT 'queued'
                CHECK (cj_status IN ('queued', 'processing', 'completed', 'failed')),
            cj_attempts INTEGER NOT NULL DEFAULT 0,
            cj_next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            cj_lease_token VARCHAR(64),
            cj_lease_until TIMESTAMPTZ,
            cj_last_error TEXT,
            cj_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""CREATE INDEX classification_jobs_due_index
        ON classification_jobs (cj_next_attempt_at, cj_photo_id)
        WHERE cj_status IN ('queued', 'processing')""")
    op.execute("""
        CREATE TABLE photo_classifications (
            pc_photo_id BIGINT PRIMARY KEY REFERENCES users_photos(up_id) ON DELETE CASCADE,
            pc_model_architecture TEXT NOT NULL,
            pc_model_run_name TEXT,
            pc_predictions JSONB NOT NULL,
            pc_completed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # Deliberately no backfill: existing photos remain unclassified.


def downgrade() -> None:
    op.execute("DROP TABLE photo_classifications")
    op.execute("DROP INDEX classification_jobs_due_index")
    op.execute("DROP TABLE classification_jobs")
