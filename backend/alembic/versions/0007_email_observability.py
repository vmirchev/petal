"""Add durable email metrics and worker liveness state.

Revision ID: 0007_email_observability
Revises: 0006_remove_email_outbox
Create Date: 2026-09-16
"""

from alembic import op

revision = "0007_email_observability"
down_revision = "0006_remove_email_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE worker_heartbeats (
            wh_worker VARCHAR(64) PRIMARY KEY,
            wh_heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""
        CREATE TABLE email_delivery_counters (
            edc_provider VARCHAR(64) NOT NULL,
            edc_outcome VARCHAR(16) NOT NULL,
            edc_total BIGINT NOT NULL DEFAULT 0 CHECK (edc_total >= 0),
            PRIMARY KEY (edc_provider, edc_outcome)
        )
    """)
    op.execute("""
        CREATE TABLE email_job_counters (
            ejc_status VARCHAR(32) PRIMARY KEY,
            ejc_total BIGINT NOT NULL DEFAULT 0 CHECK (ejc_total >= 0)
        )
    """)
    op.execute("""
        INSERT INTO email_delivery_counters (edc_provider, edc_outcome, edc_total)
        SELECT eda_provider, eda_outcome, COUNT(*)
        FROM email_delivery_attempts
        GROUP BY eda_provider, eda_outcome
    """)
    op.execute("""
        INSERT INTO email_job_counters (ejc_status, ejc_total)
        SELECT 'dead', COUNT(*) FROM email_jobs WHERE ej_status = 'dead'
    """)


def downgrade() -> None:
    op.execute("DROP TABLE email_job_counters")
    op.execute("DROP TABLE email_delivery_counters")
    op.execute("DROP TABLE worker_heartbeats")
