"""Docker health probes backed by durable worker heartbeats."""

import asyncio
import sys

from app.core.config import settings
from app.infrastructure.database import engine
from app.infrastructure.worker_heartbeats import worker_heartbeat_age_seconds


async def check(worker: str) -> bool:
    try:
        age = await worker_heartbeat_age_seconds(worker)
        return age is not None and age <= settings.worker_health_max_age_seconds
    finally:
        await engine.dispose()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m app.workers.healthcheck WORKER")
    raise SystemExit(0 if asyncio.run(check(sys.argv[1])) else 1)
