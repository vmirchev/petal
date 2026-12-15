"""Create small WebP thumbnails after an original photo reaches R2."""

import asyncio
from io import BytesIO
import logging
from uuid import uuid4

from PIL import Image, ImageOps
from sqlalchemy import text

from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat
from app.services.object_storage import delete_object, download_object, upload_image

logger = logging.getLogger("app.workers.thumbnail_worker")


def thumbnail_key(object_key: str) -> str:
    stem = object_key.rsplit(".", 1)[0]
    return f"{stem}.thumbnail.webp"


def retry_delay_seconds(attempt: int) -> int:
    """Return capped exponential retry delay for a one-based failure attempt."""
    return min(
        settings.image_thumbnail_retry_base_seconds * (2 ** (attempt - 1)),
        settings.image_thumbnail_retry_max_seconds,
    )


def create_thumbnail(content: bytes) -> bytes:
    with Image.open(BytesIO(content)) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode not in {"RGB", "RGBA"}:
            image = image.convert("RGB")
        image.thumbnail(
            (settings.image_thumbnail_max_dimension, settings.image_thumbnail_max_dimension),
            Image.Resampling.LANCZOS,
        )
        output = BytesIO()
        image.save(output, format="WEBP", quality=settings.image_thumbnail_webp_quality, method=6)
        return output.getvalue()


async def claim_photo() -> dict[str, object] | None:
    """Claim one queued or abandoned thumbnail job without double-processing it."""
    async with AsyncSessionLocal() as db:
        claim_id = uuid4()
        result = await db.execute(text("""
            WITH candidate AS (
                SELECT up_id FROM users_photos
                WHERE (up_status = 'pending' AND COALESCE(up_thumbnail_next_attempt_at, CURRENT_TIMESTAMP) <= CURRENT_TIMESTAMP)
                   OR (up_status = 'processing' AND up_processing_started_at < CURRENT_TIMESTAMP -
                        (CAST(:stale_after AS DOUBLE PRECISION) * INTERVAL '1 second'))
                ORDER BY up_created_at, up_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE users_photos photo
            SET up_status = 'processing', up_processing_started_at = CURRENT_TIMESTAMP,
                up_thumbnail_claim_id = :claim_id
            FROM candidate
            WHERE photo.up_id = candidate.up_id
            RETURNING photo.up_id, photo.up_object_key, photo.up_thumbnail_claim_id
        """), {"stale_after": settings.image_thumbnail_processing_stale_after_seconds,
               "claim_id": claim_id})
        photo = result.mappings().one_or_none()
        if photo:
            await db.execute(text("""
                INSERT INTO photo_thumbnail_attempts (pta_id, pta_photo_id)
                VALUES (:claim_id, :photo_id)
            """), {"claim_id": claim_id, "photo_id": photo["up_id"]})
        await db.commit()
        return dict(photo) if photo else None


async def mark_uploaded(photo_id: int, thumbnail_object_key: str, claim_id: object) -> bool:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            UPDATE users_photos
            SET up_status = 'uploaded', up_thumbnail_object_key = :thumbnail_key,
                up_processing_started_at = NULL, up_thumbnail_next_attempt_at = NULL,
                up_thumbnail_last_error = NULL, up_thumbnail_claim_id = NULL
            WHERE up_id = :photo_id AND up_status = 'processing'
              AND up_thumbnail_claim_id = :claim_id
            RETURNING up_id
        """), {"photo_id": photo_id, "thumbnail_key": thumbnail_object_key,
               "claim_id": claim_id})
        await db.commit()
        return result.scalar_one_or_none() is not None


async def schedule_thumbnail_retry(photo_id: int, error: Exception, claim_id: object | None = None) -> tuple[int, bool] | None:
    """Retry a failed thumbnail with backoff, retaining a terminal failure state."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            UPDATE users_photos
            SET up_thumbnail_attempts = up_thumbnail_attempts + 1,
                up_thumbnail_last_error = :error,
                up_processing_started_at = NULL, up_thumbnail_claim_id = NULL
            WHERE up_id = :photo_id AND up_status = 'processing'
              AND (:claim_id IS NULL OR up_thumbnail_claim_id = CAST(:claim_id AS UUID))
            RETURNING up_thumbnail_attempts
        """), {"photo_id": photo_id, "error": str(error)[:1000], "claim_id": claim_id})
        attempt = result.scalar_one_or_none()
        if attempt is None:
            await db.commit()
            return None
        terminal = int(attempt) >= settings.image_thumbnail_max_attempts
        delay_seconds = 0 if terminal else retry_delay_seconds(int(attempt))
        result = await db.execute(text("""
            UPDATE users_photos
            SET up_status = :status,
                up_thumbnail_next_attempt_at = CASE WHEN :terminal THEN NULL ELSE CURRENT_TIMESTAMP +
                    (CAST(:delay_seconds AS DOUBLE PRECISION) * INTERVAL '1 second') END
            WHERE up_id = :photo_id AND up_status = 'processing'
            RETURNING up_id
        """), {
            "photo_id": photo_id,
            "status": "thumbnail_failed" if terminal else "pending",
            "terminal": terminal,
            "delay_seconds": delay_seconds,
        })
        await db.commit()
        if result.scalar_one_or_none() is None:
            return None
        return int(attempt), terminal


async def release_deletion_wait(photo_id: int) -> None:
    """Let deletion proceed after this worker cleaned up its late thumbnail."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            UPDATE users_photos SET up_processing_started_at = NULL
            WHERE up_id = :photo_id AND up_status = 'deleting'
        """), {"photo_id": photo_id})
        await db.commit()


async def finish_attempt(claim_id: object) -> None:
    """A completed attempt can no longer create a late object."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM photo_thumbnail_attempts WHERE pta_id = :id"), {"id": claim_id})
        await db.commit()


async def deletion_requested(photo_id: int) -> bool:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            SELECT EXISTS (SELECT 1 FROM photo_deletion_jobs WHERE pdj_photo_id = :id)
        """), {"id": photo_id})
        return bool(result.scalar_one())


async def claim_still_current(photo_id: int, claim_id: object) -> bool:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            SELECT EXISTS (
                SELECT 1 FROM users_photos
                WHERE up_id = :id AND up_thumbnail_claim_id = :claim_id
            )
        """), {"id": photo_id, "claim_id": claim_id})
        return bool(result.scalar_one())


async def run() -> None:
    logger.info("Thumbnail worker started (max dimension %spx)", settings.image_thumbnail_max_dimension)
    heartbeat_task = asyncio.create_task(heartbeat_forever("thumbnail"))
    try:
        while True:
            photo = await claim_photo()
            if photo is None:
                await asyncio.sleep(settings.image_thumbnail_worker_poll_seconds)
                continue
            photo_id = int(photo["up_id"])
            claim_id = photo["up_thumbnail_claim_id"]
            key = thumbnail_key(str(photo["up_object_key"]))
            put_started = False
            try:
                thumbnail = create_thumbnail(await download_object(str(photo["up_object_key"])))
                put_started = True
                await upload_image(key, thumbnail, "image/webp")
                if await mark_uploaded(photo_id, key, claim_id):
                    logger.info("Created thumbnail for photo_id=%s", photo_id)
                else:
                    # A newer claim can supersede this one. It uses the same
                    # key, so only clean up when deletion was requested.
                    if await deletion_requested(photo_id):
                        await delete_object(key)
                        await release_deletion_wait(photo_id)
                        logger.info("Removed thumbnail created after deletion for photo_id=%s", photo_id)
            except Exception as error:
                logger.exception("Thumbnail creation failed for photo_id=%s", photo_id)
                # A failed PUT may have reached R2 before the error. If this
                # cleanup also fails, retain the attempt for tombstone settling.
                cleaned = not put_started
                if put_started and (await deletion_requested(photo_id) or
                                    await claim_still_current(photo_id, claim_id)):
                    try:
                        await delete_object(key)
                        cleaned = True
                    except Exception:
                        logger.exception("Could not clean up uncertain thumbnail for photo_id=%s", photo_id)
                outcome = await schedule_thumbnail_retry(photo_id, error, claim_id)
                if cleaned:
                    await finish_attempt(claim_id)
                if outcome is not None:
                    attempt, terminal = outcome
                    if terminal:
                        logger.error("Thumbnail permanently failed for photo_id=%s after %s attempts", photo_id, attempt)
                    else:
                        logger.warning(
                            "Thumbnail retry scheduled for photo_id=%s attempt=%s in %ss",
                            photo_id, attempt, retry_delay_seconds(attempt),
                        )
            else:
                await finish_attempt(claim_id)
    finally:
        await stop_heartbeat(heartbeat_task)
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
