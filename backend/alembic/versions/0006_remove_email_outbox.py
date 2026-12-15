"""Remove the Redis email outbox.

Revision ID: 0006_remove_email_outbox
Revises: 0005_photo_deletion_queue
Create Date: 2026-09-16
"""

from alembic import op

revision = "0006_remove_email_outbox"
down_revision = "0005_photo_deletion_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE email_outbox_events")
    op.execute("""CREATE INDEX email_jobs_due_index
        ON email_jobs (ej_next_attempt_at, ej_id)
        WHERE ej_status IN ('queued', 'retryable_failed')""")


def downgrade() -> None:
    op.execute("DROP INDEX email_jobs_due_index")
    op.execute("""
        CREATE TABLE email_outbox_events (
            eoe_id BIGSERIAL PRIMARY KEY,
            eoe_job_id BIGINT NOT NULL REFERENCES email_jobs(ej_id) ON DELETE CASCADE,
            eoe_type VARCHAR(64) NOT NULL DEFAULT 'email.delivery.requested',
            eoe_available_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            eoe_published_at TIMESTAMPTZ,
            eoe_locked_at TIMESTAMPTZ,
            eoe_lock_token VARCHAR(255),
            eoe_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""CREATE INDEX email_outbox_events_ready_index
        ON email_outbox_events (eoe_available_at, eoe_id) WHERE eoe_published_at IS NULL""")
    op.execute("""CREATE INDEX email_outbox_events_replay_index
        ON email_outbox_events (eoe_available_at, eoe_published_at, eoe_id)""")
