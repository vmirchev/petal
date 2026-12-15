"""Use renewable, attempt-specific leases for email jobs.

Revision ID: 0008_renewable_email_job_leases
Revises: 0007_email_observability
Create Date: 2026-09-16
"""

from alembic import op

revision = "0008_renewable_email_job_leases"
down_revision = "0007_email_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_lease_expires_at TIMESTAMPTZ")
    # Existing in-flight jobs are intentionally made recoverable immediately;
    # they have no renewable lease owned by the new worker implementation.
    op.execute("""
        UPDATE email_jobs SET ej_lease_expires_at = CURRENT_TIMESTAMP
        WHERE ej_status = 'running'
    """)
    op.execute("""CREATE INDEX email_jobs_lease_recovery_index
        ON email_jobs (ej_lease_expires_at, ej_id) WHERE ej_status = 'running'""")


def downgrade() -> None:
    op.execute("DROP INDEX email_jobs_lease_recovery_index")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_lease_expires_at")
