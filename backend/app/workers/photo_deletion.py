"""Remove photos from R2 and reconcile late thumbnail writes."""

import asyncio
import logging
from time import monotonic

from sqlalchemy import text

from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat
from app.services.object_storage import delete_object, object_exists

logger = logging.getLogger("app.workers.photo_deletion")


async def claim_photo() -> dict[str, object] | None:
    """Lease a due tombstone; an abandoned lease can be reclaimed."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            WITH candidate AS (
                SELECT pdj_photo_id FROM photo_deletion_jobs
                WHERE pdj_next_attempt_at <= CURRENT_TIMESTAMP
                  AND (pdj_started_at IS NULL OR pdj_started_at < CURRENT_TIMESTAMP -
                       (CAST(:stale_after AS DOUBLE PRECISION) * INTERVAL '1 second'))
                ORDER BY pdj_next_attempt_at, pdj_photo_id
                FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE photo_deletion_jobs job SET pdj_started_at = CURRENT_TIMESTAMP
            FROM candidate WHERE job.pdj_photo_id = candidate.pdj_photo_id
            RETURNING job.*
        """), {"stale_after": settings.image_deletion_processing_stale_after_seconds})
        job = result.mappings().one_or_none()
        await db.commit()
        return dict(job) if job else None


def keys_for(job: dict[str, object]) -> set[str]:
    keys = {str(job["pdj_original_key"]), str(job["pdj_thumbnail_key"])}
    if job["pdj_recorded_thumbnail_key"]:
        keys.add(str(job["pdj_recorded_thumbnail_key"]))
    return keys


async def reschedule_deletion(photo_id: int, prior_attempts: int) -> None:
    attempt = prior_attempts + 1
    delay = min(
        settings.image_deletion_retry_base_seconds * (2 ** min(attempt - 1, 20)),
        settings.image_deletion_retry_max_seconds,
    )
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            UPDATE photo_deletion_jobs
            SET pdj_started_at = NULL, pdj_attempts = :attempt,
                pdj_next_attempt_at = CURRENT_TIMESTAMP +
                    (CAST(:delay AS DOUBLE PRECISION) * INTERVAL '1 second')
            WHERE pdj_photo_id = :photo_id
        """), {"photo_id": photo_id, "attempt": attempt, "delay": delay})
        await db.commit()
    logger.warning("Photo deletion failed: photo_id=%s attempt=%s; retrying in %ss", photo_id, attempt, delay)


async def finish_initial_delete(photo_id: int) -> None:
    """Hide the photo permanently, retaining its tombstone for verification."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM users_photos WHERE up_id = :id AND up_status = 'deleting'"), {"id": photo_id})
        await db.execute(text("""
            UPDATE photo_deletion_jobs
            SET pdj_phase = 'verify', pdj_started_at = NULL,
                pdj_next_attempt_at = CURRENT_TIMESTAMP +
                    (CAST(:delay AS DOUBLE PRECISION) * INTERVAL '1 second')
            WHERE pdj_photo_id = :id
        """), {"id": photo_id, "delay": settings.image_deletion_verification_delay_seconds})
        await db.commit()


async def unfinished_attempt_delay(photo_id: int) -> float:
    """Wait for live attempts; give crashed attempts a bounded settling window."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            SELECT GREATEST(
                COALESCE(EXTRACT(EPOCH FROM pdj_upload_settle_until - CURRENT_TIMESTAMP), 0),
                COALESCE((
                    SELECT MAX(EXTRACT(EPOCH FROM
                        (pta_started_at + (CAST(:settle AS DOUBLE PRECISION) * INTERVAL '1 second'))
                        - CURRENT_TIMESTAMP))
                    FROM photo_thumbnail_attempts WHERE pta_photo_id = :id
                ), 0)
            )
            FROM photo_deletion_jobs WHERE pdj_photo_id = :id
        """), {"id": photo_id, "settle": max(
            settings.image_thumbnail_attempt_settle_seconds,
            settings.image_thumbnail_processing_stale_after_seconds,
        )})
        return max(float(result.scalar_one()), 0.0)


async def defer_verification(photo_id: int, delay: float) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            UPDATE photo_deletion_jobs SET pdj_started_at = NULL,
                pdj_next_attempt_at = CURRENT_TIMESTAMP +
                    (CAST(:delay AS DOUBLE PRECISION) * INTERVAL '1 second')
            WHERE pdj_photo_id = :id
        """), {"id": photo_id, "delay": max(delay, settings.image_deletion_verification_delay_seconds)})
        await db.commit()


async def complete_deletion(photo_id: int) -> None:
    """Remove the temporary job and attempt records after confirmed absence."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM photo_thumbnail_attempts WHERE pta_photo_id = :id"), {"id": photo_id})
        await db.execute(text("DELETE FROM photo_deletion_jobs WHERE pdj_photo_id = :id"), {"id": photo_id})
        await db.commit()


async def cleanup_expired_attempts() -> None:
    """Discard old crash markers when no deletion tombstone needs them."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            DELETE FROM photo_thumbnail_attempts attempt
            WHERE pta_started_at < CURRENT_TIMESTAMP -
                (CAST(:settle AS DOUBLE PRECISION) * INTERVAL '1 second')
              AND NOT EXISTS (
                  SELECT 1 FROM photo_deletion_jobs job
                  WHERE job.pdj_photo_id = attempt.pta_photo_id
              )
        """), {"settle": max(
            settings.image_thumbnail_attempt_settle_seconds,
            settings.image_thumbnail_processing_stale_after_seconds,
        )})
        await db.commit()


async def process_job(job: dict[str, object]) -> None:
    photo_id = int(job["pdj_photo_id"])
    keys = keys_for(job)
    if job["pdj_phase"] == "verify":
        delay = await unfinished_attempt_delay(photo_id)
        if delay > 0:
            await defer_verification(photo_id, delay)
            return
    # Repeat deletion after the settling window. A PUT that completed after
    # the first pass is removed before the final HEAD checks.
    for key in keys:
        await delete_object(key)
    if job["pdj_phase"] == "delete":
        await finish_initial_delete(photo_id)
        logger.info("Removed photo row; verification retained for photo_id=%s", photo_id)
        return
    if any([await object_exists(key) for key in keys]):
        raise RuntimeError(f"Photo objects still exist after deletion: photo_id={photo_id}")
    await complete_deletion(photo_id)
    logger.info("Verified R2 absence and closed tombstone for photo_id=%s", photo_id)


async def run() -> None:
    logger.info("Photo deletion worker started (polling every %ss)", settings.image_deletion_worker_poll_seconds)
    heartbeat_task = asyncio.create_task(heartbeat_forever("photo-deletion"))
    last_cleanup = 0.0
    try:
        while True:
            if monotonic() - last_cleanup >= 3600:
                await cleanup_expired_attempts()
                last_cleanup = monotonic()
            job = await claim_photo()
            if job is None:
                await asyncio.sleep(settings.image_deletion_worker_poll_seconds)
                continue
            try:
                await process_job(job)
            except Exception:
                logger.exception("Photo deletion failed for photo_id=%s", job["pdj_photo_id"])
                await reschedule_deletion(int(job["pdj_photo_id"]), int(job["pdj_attempts"]))
    finally:
        await stop_heartbeat(heartbeat_task)
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
