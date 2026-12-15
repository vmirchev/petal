"""Cancel superseded and expired authentication-code email jobs.

Revision ID: 0010_auth_code_email
Revises: 0009_email_rate_limit_metrics
Create Date: 2026-09-16
"""

from alembic import op

revision = "0010_auth_code_email"
down_revision = "0009_email_rate_limit_metrics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN u_verification_code_version INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_user_id BIGINT REFERENCES users(u_id) ON DELETE CASCADE")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_auth_code_version INTEGER")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_expires_at TIMESTAMPTZ")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_cancelled_at TIMESTAMPTZ")
    op.execute("ALTER TABLE email_jobs DROP CONSTRAINT email_jobs_status_check")
    op.execute("""ALTER TABLE email_jobs ADD CONSTRAINT email_jobs_status_check
        CHECK (ej_status IN ('queued', 'running', 'succeeded', 'retryable_failed', 'dead', 'cancelled'))""")
    op.execute("""CREATE INDEX email_jobs_auth_active_index
        ON email_jobs (ej_user_id, ej_auth_code_version, ej_id)
        WHERE ej_status IN ('queued', 'retryable_failed', 'running')
          AND ej_user_id IS NOT NULL""")


def downgrade() -> None:
    op.execute("DROP INDEX email_jobs_auth_active_index")
    op.execute("ALTER TABLE email_jobs DROP CONSTRAINT email_jobs_status_check")
    op.execute("""ALTER TABLE email_jobs ADD CONSTRAINT email_jobs_status_check
        CHECK (ej_status IN ('queued', 'running', 'succeeded', 'retryable_failed', 'dead'))""")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_cancelled_at")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_expires_at")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_auth_code_version")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_user_id")
    op.execute("ALTER TABLE users DROP COLUMN u_verification_code_version")
