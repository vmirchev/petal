"""Recover photo uploads interrupted after their database reservation."""

import asyncio
import logging

from sqlalchemy import text

from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat
from app.services.object_storage import ObjectStorageConfigurationError, object_exists

logger = logging.getLogger("app.workers.photo_upload_recovery")


async def recover_once() -> tuple[int, int]:
    """Recover stale uploads based on their durable R2 object state."""
    recovered = 0
    failed = 0
    async with AsyncSessionLocal() as db:
        # The row lock prevents two recovery processes from deciding the same row.
        result = await db.execute(text("""
            SELECT up_id, up_object_key
            FROM users_photos
            WHERE up_status = 'uploading'
              AND up_created_at < CURRENT_TIMESTAMP -
                (CAST(:stale_after_seconds AS DOUBLE PRECISION) * INTERVAL '1 second')
            ORDER BY up_created_at, up_id
            FOR UPDATE SKIP LOCKED
            LIMIT 100
        """), {"stale_after_seconds": settings.image_upload_stale_after_seconds})
        photos = result.mappings().all()

        for photo in photos:
            if await object_exists(photo["up_object_key"]):
                await db.execute(text("""
                    UPDATE users_photos SET up_status = 'pending'
                    WHERE up_id = :photo_id AND up_status = 'uploading'
                """), {"photo_id": photo["up_id"]})
                recovered += 1
            else:
                await db.execute(text("""
                    UPDATE users_photos SET up_status = 'failed'
                    WHERE up_id = :photo_id AND up_status = 'uploading'
                """), {"photo_id": photo["up_id"]})
                failed += 1
                logger.warning("Photo upload failed permanently: photo_id=%s object_key=%s", photo["up_id"], photo["up_object_key"])
        await db.commit()
    return recovered, failed


async def run() -> None:
    logger.info(
        "Photo upload recovery worker started (stale after %ss, polling every %ss)",
        settings.image_upload_stale_after_seconds,
        settings.image_upload_recovery_poll_seconds,
    )
    heartbeat_task = asyncio.create_task(heartbeat_forever("photo-upload-recovery"))
    try:
        while True:
            try:
                recovered, failed = await recover_once()
                if recovered or failed:
                    logger.info("Photo upload recovery: marked %s pending and %s failed", recovered, failed)
            except ObjectStorageConfigurationError:
                logger.exception("Photo upload recovery cannot access configured R2 storage")
            except Exception:
                logger.exception("Photo upload recovery pass failed")
            await asyncio.sleep(settings.image_upload_recovery_poll_seconds)
    finally:
        await stop_heartbeat(heartbeat_task)
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
