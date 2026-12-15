import asyncio
from contextlib import suppress
import logging

from sqlalchemy import text

from app.infrastructure.database import AsyncSessionLocal

logger = logging.getLogger(__name__)


async def record_worker_heartbeat(worker: str) -> None:
    """Record liveness in Postgres so it is visible to API and Docker checks."""
    async with AsyncSessionLocal() as db:
        await db.execute(text("""
            INSERT INTO worker_heartbeats (wh_worker, wh_heartbeat_at)
            VALUES (:worker, CURRENT_TIMESTAMP)
            ON CONFLICT (wh_worker) DO UPDATE
            SET wh_heartbeat_at = EXCLUDED.wh_heartbeat_at
        """), {"worker": worker})
        await db.commit()


async def worker_heartbeat_age_seconds(worker: str) -> float | None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            SELECT EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - wh_heartbeat_at))
            FROM worker_heartbeats WHERE wh_worker = :worker
        """), {"worker": worker})
        age = result.scalar_one_or_none()
        return float(age) if age is not None else None


async def heartbeat_forever(worker: str, interval_seconds: float = 15.0) -> None:
    """Keep liveness fresh even while a worker is handling slow external I/O."""
    while True:
        try:
            await record_worker_heartbeat(worker)
        except Exception:
            logger.exception("Unable to record worker heartbeat: worker=%s", worker)
        await asyncio.sleep(interval_seconds)


async def stop_heartbeat(task: asyncio.Task[None]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
