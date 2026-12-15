"""PostgreSQL-backed worker for durable, idempotent email jobs."""

import asyncio
from contextlib import suppress
import logging
import secrets
from sqlalchemy import text

from app.core.config import settings
from app.domain.email import (
    EmailDeliveryError,
    PermanentDeliveryError,
    RetryAfterDeliveryError,
)
from app.infrastructure.database import AsyncSessionLocal, engine
from app.infrastructure.email.attempts import record_delivery_attempt
from app.infrastructure.email.payload_crypto import EmailPayloadCryptoError, decrypt_email_payload
from app.infrastructure.email.providers import configured_email_providers
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat
from app.services.email_delivery import EmailDeliveryService

logger = logging.getLogger("app.workers.email_delivery")
delivery_service = EmailDeliveryService(configured_email_providers())


async def claim_next_job() -> dict[str, object] | None:
    """Atomically lease one due job; SKIP LOCKED permits multiple workers."""
    attempt_id = secrets.token_urlsafe(24)
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            WITH candidate AS (
                SELECT ej_id
                FROM email_jobs
                WHERE ej_status IN ('queued', 'retryable_failed')
                  AND ej_next_attempt_at <= CURRENT_TIMESTAMP
                  AND (ej_expires_at IS NULL OR ej_expires_at > CURRENT_TIMESTAMP)
                ORDER BY ej_next_attempt_at, ej_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE email_jobs job
            SET ej_status = 'running', ej_attempt_id = :attempt_id,
                ej_attempts = ej_attempts + 1, ej_started_at = CURRENT_TIMESTAMP,
                ej_lease_expires_at = CURRENT_TIMESTAMP +
                    (CAST(:lease AS DOUBLE PRECISION) * INTERVAL '1 second'),
                ej_last_error = NULL
            FROM candidate
            WHERE job.ej_id = candidate.ej_id
            RETURNING job.ej_id, job.ej_encrypted_payload, job.ej_payload_nonce,
                      job.ej_wrapped_key, job.ej_wrapped_key_nonce,
                      job.ej_payload_key_version, job.ej_idempotency_key,
                      job.ej_attempt_id, job.ej_attempts
        """), {"attempt_id": attempt_id, "lease": settings.email_job_lease_seconds})
        job = result.mappings().one_or_none()
        await db.commit()
        return dict(job) if job else None


async def complete_job(job_id: int, attempt_id: str) -> bool:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            UPDATE email_jobs SET ej_status = 'succeeded', ej_completed_at = CURRENT_TIMESTAMP,
                ej_attempt_id = NULL, ej_lease_expires_at = NULL,
                ej_recipient = NULL, ej_subject = NULL, ej_body = NULL,
                ej_encrypted_payload = NULL, ej_payload_nonce = NULL,
                ej_wrapped_key = NULL, ej_wrapped_key_nonce = NULL,
                ej_payload_key_version = NULL
            WHERE ej_id = :job_id AND ej_status = 'running' AND ej_attempt_id = :attempt_id
        """), {"job_id": job_id, "attempt_id": attempt_id})
        await db.commit()
        return result.rowcount == 1


async def fail_job(job: dict[str, object], error: Exception) -> bool:
    """Persist retry state atomically."""
    job_id = int(job["ej_id"])
    attempt_id = str(job["ej_attempt_id"])
    attempts = int(job["ej_attempts"])
    async with AsyncSessionLocal() as db:
        parameters = {"job_id": job_id, "attempt_id": attempt_id, "error": str(error)[:2000]}
        is_dead = isinstance(error, PermanentDeliveryError) or attempts >= settings.email_job_max_delivery_rounds
        if is_dead:
            result = await db.execute(text("""
                UPDATE email_jobs SET ej_status = 'dead', ej_attempt_id = NULL,
                    ej_lease_expires_at = NULL,
                    ej_last_error = :error, ej_dead_at = CURRENT_TIMESTAMP,
                    ej_recipient = NULL, ej_subject = NULL, ej_body = NULL,
                    ej_encrypted_payload = NULL, ej_payload_nonce = NULL,
                    ej_wrapped_key = NULL, ej_wrapped_key_nonce = NULL,
                    ej_payload_key_version = NULL
                WHERE ej_id = :job_id AND ej_status = 'running' AND ej_attempt_id = :attempt_id
            """), parameters)
        else:
            retry_delay = settings.email_job_retry_base_seconds * (
                settings.email_job_retry_backoff_multiplier ** (attempts - 1)
            )
            if isinstance(error, RetryAfterDeliveryError):
                retry_delay = max(retry_delay, error.retry_after_seconds)
            parameters["delay"] = retry_delay
            result = await db.execute(text("""
                UPDATE email_jobs SET ej_status = 'retryable_failed', ej_attempt_id = NULL,
                    ej_lease_expires_at = NULL,
                    ej_last_error = :error, ej_next_attempt_at = CURRENT_TIMESTAMP +
                    (CAST(:delay AS DOUBLE PRECISION) * INTERVAL '1 second')
                WHERE ej_id = :job_id AND ej_status = 'running' AND ej_attempt_id = :attempt_id
                RETURNING ej_next_attempt_at
            """), parameters)
            result.scalar_one_or_none()
        updated = result.rowcount == 1
        if updated and is_dead:
            await db.execute(text("""
                INSERT INTO email_job_counters (ejc_status, ejc_total)
                VALUES ('dead', 1)
                ON CONFLICT (ejc_status) DO UPDATE
                SET ejc_total = email_job_counters.ejc_total + 1
            """))
        await db.commit()
        return updated


async def recover_one_stalled_job() -> bool:
    """A stale attempt is rescheduled; its old worker cannot overwrite a new one."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            WITH stalled AS (
                SELECT ej_id FROM email_jobs WHERE ej_status = 'running'
                  AND COALESCE(
                    ej_lease_expires_at,
                    ej_started_at + (CAST(:lease AS DOUBLE PRECISION) * INTERVAL '1 second')
                  ) < CURRENT_TIMESTAMP
                ORDER BY ej_lease_expires_at NULLS FIRST, ej_id FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE email_jobs j SET ej_status = 'retryable_failed', ej_attempt_id = NULL,
                ej_lease_expires_at = NULL,
                ej_last_error = 'attempt timed out; scheduled for recovery',
                ej_next_attempt_at = CURRENT_TIMESTAMP
            FROM stalled WHERE j.ej_id = stalled.ej_id RETURNING j.ej_id
        """), {"lease": settings.email_job_lease_seconds})
        job_id = result.scalar_one_or_none()
        await db.commit()
        return job_id is not None


async def cancel_expired_jobs() -> int:
    """Never claim expired auth-code jobs; retain a short audit record instead."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            UPDATE email_jobs
            SET ej_status = 'cancelled', ej_attempt_id = NULL, ej_lease_expires_at = NULL,
                ej_cancelled_at = CURRENT_TIMESTAMP,
                ej_last_error = 'authentication code expired before delivery',
                ej_recipient = NULL, ej_subject = NULL, ej_body = NULL,
                ej_encrypted_payload = NULL, ej_payload_nonce = NULL,
                ej_wrapped_key = NULL, ej_wrapped_key_nonce = NULL,
                ej_payload_key_version = NULL
            WHERE ej_status IN ('queued', 'retryable_failed', 'running')
              AND ej_expires_at IS NOT NULL AND ej_expires_at <= CURRENT_TIMESTAMP
        """))
        await db.commit()
        return result.rowcount


async def job_is_deliverable(job_id: int, attempt_id: str) -> bool:
    """Reject an expired or superseded auth code immediately before provider I/O."""
    async with AsyncSessionLocal() as db:
        cancelled = await db.execute(text("""
            UPDATE email_jobs job
            SET ej_status = 'cancelled', ej_attempt_id = NULL, ej_lease_expires_at = NULL,
                ej_cancelled_at = CURRENT_TIMESTAMP,
                ej_last_error = CASE
                    WHEN job.ej_expires_at <= CURRENT_TIMESTAMP
                        THEN 'authentication code expired before delivery'
                    ELSE 'superseded by a newer authentication code'
                END,
                ej_recipient = NULL, ej_subject = NULL, ej_body = NULL,
                ej_encrypted_payload = NULL, ej_payload_nonce = NULL,
                ej_wrapped_key = NULL, ej_wrapped_key_nonce = NULL,
                ej_payload_key_version = NULL
            WHERE job.ej_id = :job_id AND job.ej_status = 'running'
              AND job.ej_attempt_id = :attempt_id
              AND job.ej_user_id IS NOT NULL
              AND (
                job.ej_expires_at <= CURRENT_TIMESTAMP
                OR NOT EXISTS (
                    SELECT 1 FROM users u
                    WHERE u.u_id = job.ej_user_id
                      AND u.u_verification_code_version = job.ej_auth_code_version
                )
              )
        """), {"job_id": job_id, "attempt_id": attempt_id})
        if cancelled.rowcount == 1:
            await db.commit()
            return False
        valid = await db.execute(text("""
            SELECT 1 FROM email_jobs job
            LEFT JOIN users u ON u.u_id = job.ej_user_id
            WHERE job.ej_id = :job_id AND job.ej_status = 'running'
              AND job.ej_attempt_id = :attempt_id
              AND (
                job.ej_user_id IS NULL
                OR (job.ej_expires_at > CURRENT_TIMESTAMP
                    AND u.u_verification_code_version = job.ej_auth_code_version)
              )
        """), {"job_id": job_id, "attempt_id": attempt_id})
        await db.commit()
        return valid.scalar_one_or_none() is not None


def lease_renewal_interval_seconds() -> float:
    """Renew comfortably before expiry, even if a short lease is configured."""
    return max(1.0, min(
        float(settings.email_job_lease_renewal_seconds),
        float(settings.email_job_lease_seconds) / 3,
    ))


async def renew_job_lease(job_id: int, attempt_id: str) -> bool:
    """Extend only the active worker's lease; a reclaimed attempt cannot renew."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            UPDATE email_jobs
            SET ej_lease_expires_at = CURRENT_TIMESTAMP +
                (CAST(:lease AS DOUBLE PRECISION) * INTERVAL '1 second')
            WHERE ej_id = :job_id AND ej_status = 'running' AND ej_attempt_id = :attempt_id
        """), {
            "job_id": job_id,
            "attempt_id": attempt_id,
            "lease": settings.email_job_lease_seconds,
        })
        await db.commit()
        return result.rowcount == 1


async def renew_job_lease_forever(job_id: int, attempt_id: str) -> None:
    while True:
        await asyncio.sleep(lease_renewal_interval_seconds())
        try:
            if not await renew_job_lease(job_id, attempt_id):
                logger.warning("Email job id=%s lease is no longer owned by this worker", job_id)
                return
        except Exception:
            logger.exception("Unable to renew email job lease: job_id=%s", job_id)


async def stop_lease_renewal(task: asyncio.Task[None]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def process_job(job: dict[str, object]) -> None:
    job_id = int(job["ej_id"])
    attempt_id = str(job["ej_attempt_id"])
    if not await job_is_deliverable(job_id, attempt_id):
        logger.info("Email job id=%s cancelled before delivery", job_id)
        return
    lease_task = asyncio.create_task(renew_job_lease_forever(job_id, attempt_id))

    async def record_attempt(provider: str, error: EmailDeliveryError | None) -> None:
        await record_delivery_attempt(
            job_id=job_id, attempt_id=attempt_id, delivery_round=int(job["ej_attempts"]),
            provider=provider, outcome="failed" if error else "succeeded", error=error,
        )

    try:
        email = decrypt_email_payload(job)
        provider = await delivery_service.deliver(
            email,
            idempotency_key=str(job["ej_idempotency_key"]), on_attempt=record_attempt,
        )
    except EmailPayloadCryptoError:
        await fail_job(job, EmailDeliveryError("Email payload cannot be decrypted"))
        logger.exception("Email job id=%s has an unreadable payload", job_id)
    except EmailDeliveryError as error:
        await fail_job(job, error)
        logger.exception("Email job id=%s failed", job_id)
    else:
        if await complete_job(job_id, attempt_id):
            logger.info("Email job id=%s succeeded through %s", job_id, provider)
    finally:
        await stop_lease_renewal(lease_task)


async def run() -> None:
    heartbeat_task = asyncio.create_task(heartbeat_forever("email-delivery"))
    try:
        logger.info("PostgreSQL email job worker started")
        while True:
            await recover_one_stalled_job()
            await cancel_expired_jobs()
            job = await claim_next_job()
            if job is None:
                await asyncio.sleep(settings.email_worker_poll_seconds)
                continue
            await process_job(job)
    finally:
        await stop_heartbeat(heartbeat_task)
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
