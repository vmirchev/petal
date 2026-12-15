"""Add a durable per-provider email rate-limit counter.

Revision ID: 0009_email_rate_limit_metrics
Revises: 0008_renewable_email_job_leases
Create Date: 2026-09-16
"""

from alembic import op

revision = "0009_email_rate_limit_metrics"
down_revision = "0008_renewable_email_job_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE email_provider_rate_limit_counters (
            eprlc_provider VARCHAR(64) PRIMARY KEY,
            eprlc_total BIGINT NOT NULL DEFAULT 0 CHECK (eprlc_total >= 0)
        )
    """)
    op.execute("""
        INSERT INTO email_provider_rate_limit_counters (eprlc_provider, eprlc_total)
        SELECT eda_provider, COUNT(*)
        FROM email_delivery_attempts
        WHERE eda_error_type = 'ProviderQuotaExceededError'
        GROUP BY eda_provider
    """)


def downgrade() -> None:
    op.execute("DROP TABLE email_provider_rate_limit_counters")
