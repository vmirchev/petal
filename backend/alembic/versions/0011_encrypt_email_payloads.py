"""Envelope-encrypt durable email payloads and purge legacy plaintext.

Revision ID: 0011_encrypt_payloads
Revises: 0010_auth_code_email
Create Date: 2026-09-16
"""

from alembic import op

revision = "0011_encrypt_payloads"
down_revision = "0010_auth_code_email"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE email_jobs ALTER COLUMN ej_recipient DROP NOT NULL")
    op.execute("ALTER TABLE email_jobs ALTER COLUMN ej_subject DROP NOT NULL")
    op.execute("ALTER TABLE email_jobs ALTER COLUMN ej_body DROP NOT NULL")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_encrypted_payload TEXT")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_payload_nonce VARCHAR(64)")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_wrapped_key TEXT")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_wrapped_key_nonce VARCHAR(64)")
    op.execute("ALTER TABLE email_jobs ADD COLUMN ej_payload_key_version VARCHAR(64)")
    # Existing plaintext payloads cannot be encrypted safely in a schema migration.
    # Cancel active legacy jobs and wipe every retained plaintext payload.
    op.execute("""
        UPDATE email_jobs
        SET ej_status = CASE WHEN ej_status IN ('queued', 'retryable_failed', 'running')
                             THEN 'cancelled' ELSE ej_status END,
            ej_attempt_id = NULL,
            ej_lease_expires_at = NULL,
            ej_cancelled_at = CASE WHEN ej_status IN ('queued', 'retryable_failed', 'running')
                                   THEN CURRENT_TIMESTAMP ELSE ej_cancelled_at END,
            ej_last_error = CASE WHEN ej_status IN ('queued', 'retryable_failed', 'running')
                                 THEN 'legacy plaintext payload removed; request a new code' ELSE ej_last_error END,
            ej_recipient = NULL, ej_subject = NULL, ej_body = NULL
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_payload_key_version")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_wrapped_key_nonce")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_wrapped_key")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_payload_nonce")
    op.execute("ALTER TABLE email_jobs DROP COLUMN ej_encrypted_payload")
