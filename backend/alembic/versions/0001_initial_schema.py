"""Initial MVP schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-09-13
"""

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE users (
            u_id BIGSERIAL PRIMARY KEY,
            u_email VARCHAR(320) NOT NULL UNIQUE,
            u_verification_code VARCHAR(64),
            u_verification_code_expiration_time TIMESTAMPTZ,
            u_verification_attempts INTEGER NOT NULL DEFAULT 0,
            u_full_name VARCHAR(255),
            u_registration_date TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            u_remember_token VARCHAR(64)
        )
    """)
    op.execute("""CREATE UNIQUE INDEX users_u_remember_token_unique
        ON users (u_remember_token) WHERE u_remember_token IS NOT NULL""")
    op.execute("""
        CREATE TABLE user_sessions (
            us_id BIGSERIAL PRIMARY KEY,
            us_user_id BIGINT NOT NULL REFERENCES users(u_id) ON DELETE CASCADE,
            us_token_hash VARCHAR(64) NOT NULL UNIQUE,
            us_device_id VARCHAR(128),
            us_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            us_last_used_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            us_revoked_at TIMESTAMPTZ
        )
    """)
    op.execute("""CREATE INDEX user_sessions_active_token_index
        ON user_sessions (us_token_hash) WHERE us_revoked_at IS NULL""")
    op.execute("""CREATE INDEX user_sessions_user_index
        ON user_sessions (us_user_id, us_created_at DESC) WHERE us_revoked_at IS NULL""")
    op.execute("""
        CREATE TABLE auth_rate_limit_events (
            arle_id BIGSERIAL PRIMARY KEY,
            arle_kind VARCHAR(32) NOT NULL CHECK (arle_kind IN ('code_requested', 'verify_failed')),
            arle_email VARCHAR(320) NOT NULL,
            arle_ip VARCHAR(64) NOT NULL,
            arle_device_id VARCHAR(128),
            arle_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""CREATE INDEX auth_rate_limit_events_email_index
        ON auth_rate_limit_events (arle_kind, arle_email, arle_created_at DESC)""")
    op.execute("""CREATE INDEX auth_rate_limit_events_ip_index
        ON auth_rate_limit_events (arle_kind, arle_ip, arle_created_at DESC)""")
    op.execute("""CREATE INDEX auth_rate_limit_events_device_index
        ON auth_rate_limit_events (arle_kind, arle_device_id, arle_created_at DESC)
        WHERE arle_device_id IS NOT NULL""")
    op.execute("""
        CREATE TABLE auth_login_locks (
            all_email VARCHAR(320) PRIMARY KEY,
            all_locked_until TIMESTAMPTZ NOT NULL,
            all_reason VARCHAR(64) NOT NULL,
            all_updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    op.execute("""
        CREATE TABLE email_jobs (
            ej_id BIGSERIAL PRIMARY KEY,
            ej_recipient VARCHAR(320) NOT NULL,
            ej_subject VARCHAR(998) NOT NULL,
            ej_body TEXT NOT NULL,
            ej_idempotency_key VARCHAR(255) NOT NULL UNIQUE,
            ej_status VARCHAR(32) NOT NULL DEFAULT 'queued',
            ej_attempt_id VARCHAR(255),
            ej_attempts INTEGER NOT NULL DEFAULT 0 CHECK (ej_attempts >= 0),
            ej_started_at TIMESTAMPTZ,
            ej_next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            ej_completed_at TIMESTAMPTZ,
            ej_last_error TEXT,
            ej_dead_at TIMESTAMPTZ,
            ej_created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT email_jobs_status_check CHECK (ej_status IN ('queued', 'running', 'succeeded', 'retryable_failed', 'dead'))
        )
    """)
    op.execute("""CREATE INDEX email_jobs_recovery_index
        ON email_jobs (ej_started_at, ej_id) WHERE ej_status = 'running'""")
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
    op.execute("""
        CREATE TABLE email_delivery_attempts (
            eda_id BIGSERIAL PRIMARY KEY,
            eda_job_id BIGINT NOT NULL REFERENCES email_jobs(ej_id) ON DELETE CASCADE,
            eda_attempt_id VARCHAR(255) NOT NULL,
            eda_delivery_round INTEGER NOT NULL CHECK (eda_delivery_round > 0),
            eda_provider VARCHAR(64) NOT NULL,
            eda_outcome VARCHAR(16) NOT NULL CHECK (eda_outcome IN ('succeeded', 'failed')),
            eda_attempted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            eda_error_type VARCHAR(128),
            eda_error_message TEXT,
            eda_provider_message_id VARCHAR(255)
        )
    """)
    op.execute("""CREATE INDEX email_delivery_attempts_job_index
        ON email_delivery_attempts (eda_job_id, eda_attempted_at DESC)""")
    op.execute("""CREATE INDEX email_delivery_attempts_provider_outcome_index
        ON email_delivery_attempts (eda_provider, eda_outcome, eda_attempted_at DESC)""")


def downgrade() -> None:
    op.execute("DROP TABLE email_delivery_attempts")
    op.execute("DROP TABLE email_outbox_events")
    op.execute("DROP TABLE email_jobs")
    op.execute("DROP TABLE auth_login_locks")
    op.execute("DROP TABLE auth_rate_limit_events")
    op.execute("DROP TABLE user_sessions")
    op.execute("DROP TABLE users")
