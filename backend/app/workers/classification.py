"""Classify stored photos through the private ML API with durable retries."""

import asyncio
import json
import logging
import math
from urllib.request import Request, urlopen
from uuid import uuid4

from sqlalchemy import text

from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat
from app.services.object_storage import download_object
from app.services.shadow_classification import enqueue_sampled

logger = logging.getLogger(__name__)


def retry_delay_seconds(attempt: int) -> int:
    return min(settings.classification_retry_base_seconds * (2 ** min(attempt - 1, 20)),
               settings.classification_retry_max_seconds)


def validate_classification_response(result: dict) -> dict:
    model = result["model"]
    predictions = result["predictions"]
    recognition_status = result.get("recognition_status")
    if not isinstance(model.get("architecture"), str) or not isinstance(predictions, list):
        raise ValueError("Invalid classification response")
    if recognition_status not in ("recognized", "unknown", "not_evaluated"):
        raise ValueError("Invalid recognition status")
    if (recognition_status == "unknown" and predictions) or (recognition_status != "unknown" and not predictions):
        raise ValueError("Recognition status and predictions disagree")
    if model["architecture"] == "siglip2" and recognition_status == "not_evaluated":
        raise ValueError("SigLIP2 response has no unknown detection")
    score, threshold = result.get("energy_score"), result.get("energy_threshold")
    if recognition_status in ("recognized", "unknown"):
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (score, threshold)):
            raise ValueError("Invalid energy score or threshold")
        if (score < threshold) != (recognition_status == "unknown"):
            raise ValueError("Energy score and recognition status disagree")
    for prediction in predictions:
        if not isinstance(prediction.get("class_name"), str) or not 0 <= prediction.get("confidence", -1) <= 1:
            raise ValueError("Invalid prediction")
    return result


def predict_sync(content: bytes, content_type: str, *, api_url: str | None = None, timeout: float = 90) -> dict:
    """Send one original to the internal inference service."""
    boundary = uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"photo\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    request = Request(
        (api_url or settings.classification_api_url).rstrip("/") + "/predict",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Accept": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    return validate_classification_response(result)


async def claim_photo() -> dict | None:
    token = uuid4().hex
    async with AsyncSessionLocal() as db:
        # A worker may disappear mid-inference. Expired final attempts still
        # need a visible terminal state even if no exception was recorded.
        await db.execute(text("""
            UPDATE classification_jobs
            SET cj_status = 'failed', cj_lease_token = NULL, cj_lease_until = NULL,
                cj_last_error = 'Classification worker stopped before completing its final attempt.'
            WHERE cj_status = 'processing' AND cj_lease_until < CURRENT_TIMESTAMP
              AND cj_attempts >= :max_attempts
        """), {"max_attempts": settings.classification_max_attempts})
        result = await db.execute(text("""
            WITH candidate AS (
                SELECT job.cj_photo_id FROM classification_jobs job
                JOIN users_photos photo ON photo.up_id = job.cj_photo_id
                WHERE photo.up_status IN ('uploaded', 'thumbnail_failed')
                  AND ((job.cj_status = 'queued' AND job.cj_next_attempt_at <= CURRENT_TIMESTAMP)
                    OR (job.cj_status = 'processing' AND job.cj_lease_until < CURRENT_TIMESTAMP
                        AND job.cj_attempts < :max_attempts))
                ORDER BY job.cj_next_attempt_at, job.cj_photo_id
                FOR UPDATE OF photo, job SKIP LOCKED LIMIT 1
            )
            UPDATE classification_jobs job
            SET cj_status = 'processing', cj_attempts = cj_attempts + 1,
                cj_lease_token = :token,
                cj_lease_until = CURRENT_TIMESTAMP + (CAST(:lease_seconds AS DOUBLE PRECISION) * INTERVAL '1 second')
            FROM candidate, users_photos photo
            WHERE job.cj_photo_id = candidate.cj_photo_id AND photo.up_id = candidate.cj_photo_id
            RETURNING job.cj_photo_id, job.cj_attempts, photo.up_object_key, photo.up_content_type
        """), {"token": token, "lease_seconds": settings.classification_lease_seconds,
               "max_attempts": settings.classification_max_attempts})
        row = result.mappings().one_or_none()
        await db.commit()
        return {**dict(row), "lease_token": token} if row else None


async def complete_photo(photo_id: int, token: str, result: dict) -> bool:
    async with AsyncSessionLocal() as db:
        # Lock the photo before writing a result so deletion cannot race it.
        photo = await db.execute(text("""
            SELECT up_id FROM users_photos WHERE up_id = :photo_id
              AND up_status IN ('uploaded', 'thumbnail_failed') FOR UPDATE
        """), {"photo_id": photo_id})
        if photo.scalar_one_or_none() is None:
            return False
        updated = await db.execute(text("""
            UPDATE classification_jobs SET cj_status = 'completed', cj_lease_token = NULL,
                cj_lease_until = NULL, cj_last_error = NULL
            WHERE cj_photo_id = :photo_id AND cj_status = 'processing' AND cj_lease_token = :token
            RETURNING cj_photo_id
        """), {"photo_id": photo_id, "token": token})
        if updated.scalar_one_or_none() is None:
            return False
        await db.execute(text("""
            INSERT INTO photo_classifications
                (pc_photo_id, pc_model_architecture, pc_model_run_name,
                 pc_recognition_status, pc_energy_score, pc_energy_threshold, pc_predictions)
            VALUES (:photo_id, :architecture, :run_name,
                    :recognition_status, :energy_score, :energy_threshold, CAST(:predictions AS JSONB))
            ON CONFLICT (pc_photo_id) DO UPDATE SET
                pc_model_architecture = EXCLUDED.pc_model_architecture,
                pc_model_run_name = EXCLUDED.pc_model_run_name,
                pc_recognition_status = EXCLUDED.pc_recognition_status,
                pc_energy_score = EXCLUDED.pc_energy_score,
                pc_energy_threshold = EXCLUDED.pc_energy_threshold,
                pc_predictions = EXCLUDED.pc_predictions,
                pc_completed_at = CURRENT_TIMESTAMP
        """), {
            "photo_id": photo_id, "architecture": result["model"]["architecture"],
            "run_name": result["model"].get("source_run_name"),
            "recognition_status": result["recognition_status"],
            "energy_score": result.get("energy_score"),
            "energy_threshold": result.get("energy_threshold"),
            "predictions": json.dumps(result["predictions"]),
        })
        await db.commit()
        return True


async def fail_photo(photo_id: int, token: str, attempt: int, error: Exception) -> None:
    terminal = attempt >= settings.classification_max_attempts
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            UPDATE classification_jobs SET
                cj_status = :status, cj_lease_token = NULL, cj_lease_until = NULL,
                cj_next_attempt_at = CURRENT_TIMESTAMP + (CAST(:delay AS DOUBLE PRECISION) * INTERVAL '1 second'),
                cj_last_error = :error
            WHERE cj_photo_id = :photo_id AND cj_status = 'processing' AND cj_lease_token = :token
        """), {
            "photo_id": photo_id, "token": token,
            "status": "failed" if terminal else "queued",
            "delay": 0 if terminal else retry_delay_seconds(attempt),
            "error": str(error)[:1000],
        })
        await db.commit()


async def run() -> None:
    heartbeat = asyncio.create_task(heartbeat_forever("classification"))
    try:
        while True:
            try:
                job = await claim_photo()
                if job is None:
                    await asyncio.sleep(settings.classification_worker_poll_seconds)
                    continue
                photo_id = int(job["cj_photo_id"])
                try:
                    content = await download_object(str(job["up_object_key"]))
                    result = await asyncio.to_thread(predict_sync, content, str(job["up_content_type"]))
                    if await complete_photo(photo_id, str(job["lease_token"]), result):
                        await enqueue_sampled(photo_id, result)
                except Exception as error:
                    logger.exception("Classification failed for photo_id=%s", photo_id)
                    await fail_photo(photo_id, str(job["lease_token"]), int(job["cj_attempts"]), error)
            except Exception:
                logger.exception("Classification worker pass failed")
                await asyncio.sleep(settings.classification_worker_poll_seconds)
    finally:
        await stop_heartbeat(heartbeat)
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
