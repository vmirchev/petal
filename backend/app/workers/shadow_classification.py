"""Run challenger inference independently of the production worker."""

import argparse
import asyncio
import logging
from http.client import HTTPException as UpstreamHTTPException
from urllib.error import HTTPError, URLError

from botocore.exceptions import ClientError, ConnectionError as StorageConnectionError, ReadTimeoutError

from app.core.config import settings
from app.infrastructure.database import engine
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat
from app.services.object_storage import download_object
from app.services.shadow_classification import cancel_run, claim, finish
from app.workers.classification import predict_sync

logger = logging.getLogger(__name__)


def is_transient(error: Exception) -> bool:
    if isinstance(error, HTTPError):
        return error.code == 429 or error.code >= 500
    if isinstance(error, ClientError):
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return status == 429 or status >= 500
    return isinstance(error, (URLError, OSError, UpstreamHTTPException, StorageConnectionError, ReadTimeoutError))


async def process(job: dict, expected_run: str) -> None:
    try:
        original = await asyncio.wait_for(download_object(job["up_object_key"]), timeout=60)
        result = await asyncio.to_thread(
            predict_sync, original, job["up_content_type"],
            api_url=settings.shadow_classifier_url, timeout=45,
        )
    except Exception as error:
        logger.warning("Challenger inference failed for job_id=%s (%s)", job["id"], type(error).__name__)
        retry = is_transient(error)
        await finish(job, reason="Challenger or storage temporarily unavailable" if retry else "Challenger request failed",
                     retry=retry)
        return
    if result["model"].get("source_run_name") != expected_run:
        logger.error("Unexpected model run returned for shadow job_id=%s", job["id"])
        await finish(job, reason="Unexpected challenger model run")
        return
    await finish(job, result=result)


async def run() -> None:
    expected_run = settings.shadow_challenger_run.strip()
    if not expected_run:
        raise ValueError("SHADOW_CHALLENGER_RUN is required for the shadow worker")
    heartbeat = asyncio.create_task(heartbeat_forever("shadow-classification"))
    try:
        while True:
            try:
                job = await claim(expected_run)
                if job:
                    await process(job, expected_run)
                    continue
            except Exception:
                logger.exception("Shadow classification worker pass failed")
            await asyncio.sleep(settings.classification_worker_poll_seconds)
    finally:
        await stop_heartbeat(heartbeat)
        await engine.dispose()


async def cancel(run_name: str) -> None:
    try:
        print(f"Cancelled {await cancel_run(run_name)} shadow jobs.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cancel-run", metavar="RUN_NAME")
    args = parser.parse_args()
    asyncio.run(cancel(args.cancel_run) if args.cancel_run else run())
