"""Best-effort admission and durable challenger jobs."""

import asyncio
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import text

from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal
from app.observability import record_operational_failure

logger = logging.getLogger(__name__)


def in_sample(photo_id: int, percent: int) -> bool:
    bucket = int.from_bytes(hashlib.sha256(str(photo_id).encode()).digest()[:8], "big") % 100
    return bucket < percent


async def enqueue(photo_id: int, result: dict, challenger_run: str) -> None:
    champion_run = result["model"].get("source_run_name")
    if not champion_run or champion_run == challenger_run:
        return
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            INSERT INTO shadow_classification_jobs (photo_id, champion_run, challenger_run, champion_result)
            SELECT up_id, :champion, :challenger, CAST(:result AS JSONB)
            FROM users_photos
            WHERE up_id = :photo_id AND up_status IN ('uploaded', 'thumbnail_failed')
            ON CONFLICT (photo_id, champion_run, challenger_run) DO NOTHING
        """), {"photo_id": photo_id, "champion": champion_run,
               "challenger": challenger_run, "result": json.dumps(result)})
        await db.commit()


async def enqueue_sampled(photo_id: int, result: dict) -> None:
    if not settings.shadow_sample_percent or not in_sample(photo_id, settings.shadow_sample_percent):
        return
    try:
        if not settings.shadow_challenger_run.strip():
            raise ValueError("SHADOW_CHALLENGER_RUN is required for shadow sampling")
        await asyncio.wait_for(enqueue(photo_id, result, settings.shadow_challenger_run), timeout=1)
    except Exception:
        logger.exception("Could not enqueue shadow classification for photo_id=%s", photo_id)
        try:
            await asyncio.wait_for(record_operational_failure("shadow", "enqueue"), timeout=1)
        except TimeoutError:
            logger.warning("Could not record shadow enqueue failure count")


async def claim(challenger_run: str) -> dict | None:
    token = uuid4().hex
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            UPDATE shadow_classification_jobs
            SET status = 'failed', lease_token = NULL, lease_until = NULL,
                error_reason = CASE WHEN created_at <= now() - INTERVAL '24 hours'
                                    THEN 'Job expired' ELSE 'Worker lease expired' END,
                finished_at = now()
            WHERE status IN ('queued', 'processing') AND (
                created_at <= now() - INTERVAL '24 hours'
                OR (status = 'processing' AND lease_until <= now() AND attempts >= 2)
            )
        """))
        row = (await db.execute(text("""
            WITH candidate AS (
                SELECT job.id FROM shadow_classification_jobs job
                JOIN users_photos photo ON photo.up_id = job.photo_id
                WHERE job.challenger_run = :run AND photo.up_status IN ('uploaded', 'thumbnail_failed')
                  AND ((job.status = 'queued' AND job.next_attempt_at <= now())
                    OR (job.status = 'processing' AND job.lease_until <= now() AND job.attempts < 2))
                ORDER BY job.next_attempt_at, job.id
                FOR UPDATE OF job SKIP LOCKED LIMIT 1
            )
            UPDATE shadow_classification_jobs job
            SET status = 'processing', attempts = attempts + 1,
                lease_token = :token, lease_until = now() + INTERVAL '5 minutes'
            FROM candidate, users_photos photo
            WHERE job.id = candidate.id AND photo.up_id = job.photo_id
            RETURNING job.id, job.photo_id, job.attempts, job.lease_token,
                      photo.up_object_key, photo.up_content_type
        """), {"run": challenger_run, "token": token})).mappings().one_or_none()
        await db.commit()
        return dict(row) if row else None


async def finish(job: dict, *, result: dict | None = None, reason: str | None = None, retry: bool = False) -> bool:
    status = "completed" if result is not None else "queued" if retry and job["attempts"] < 2 else "failed"
    async with AsyncSessionLocal() as db:
        photo = await db.execute(text("""
            SELECT up_id FROM users_photos WHERE up_id = :photo_id
              AND up_status IN ('uploaded', 'thumbnail_failed') FOR UPDATE
        """), {"photo_id": job["photo_id"]})
        if photo.scalar_one_or_none() is None:
            return False
        row = await db.execute(text("""
            UPDATE shadow_classification_jobs
            SET status = :status, challenger_result = CAST(:result AS JSONB), error_reason = :reason,
                lease_token = NULL, lease_until = NULL,
                next_attempt_at = now() + INTERVAL '30 seconds',
                finished_at = CASE WHEN :status = 'queued' THEN NULL ELSE now() END
            WHERE id = :id AND status = 'processing' AND lease_token = :token
              AND lease_until > now() AND created_at > now() - INTERVAL '24 hours'
            RETURNING id
        """), {"status": status, "result": json.dumps(result) if result is not None else None,
               "reason": reason, "id": job["id"], "token": job["lease_token"]})
        updated = row.scalar_one_or_none() is not None
        await db.commit()
        return updated


async def cancel_run(challenger_run: str) -> int:
    async with AsyncSessionLocal() as db:
        updated = await db.execute(text("""
            UPDATE shadow_classification_jobs
            SET status = 'cancelled', finished_at = now(), lease_token = NULL, lease_until = NULL,
                error_reason = 'Run stopped by operator'
            WHERE challenger_run = :run AND status IN ('queued', 'processing')
        """), {"run": challenger_run})
        await db.commit()
        return updated.rowcount
