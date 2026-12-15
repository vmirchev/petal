"""Retention cleanup for completed email jobs and their delivery metadata."""

import asyncio
import logging

from sqlalchemy import text

from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.infrastructure.worker_heartbeats import heartbeat_forever, stop_heartbeat

logger = logging.getLogger("app.workers.email_cleanup")


async def cleanup_once() -> tuple[int, int, int, int]:
    """Remove expired records; job deletion cascades to delivery attempts."""
    async with AsyncSessionLocal() as db:
        succeeded = await db.execute(text("""
            DELETE FROM email_jobs
            WHERE ej_status = 'succeeded' AND ej_completed_at < CURRENT_TIMESTAMP -
                (CAST(:days AS DOUBLE PRECISION) * INTERVAL '1 day')
        """), {"days": settings.email_succeeded_job_retention_days})
        dead = await db.execute(text("""
            DELETE FROM email_jobs
            WHERE ej_status = 'dead' AND ej_dead_at < CURRENT_TIMESTAMP -
                (CAST(:days AS DOUBLE PRECISION) * INTERVAL '1 day')
        """), {"days": settings.email_dead_job_retention_days})
        cancelled = await db.execute(text("""
            DELETE FROM email_jobs
            WHERE ej_status = 'cancelled' AND ej_cancelled_at < CURRENT_TIMESTAMP -
                (CAST(:days AS DOUBLE PRECISION) * INTERVAL '1 day')
        """), {"days": settings.email_cancelled_job_retention_days})
        auth_events = await db.execute(text("""
            DELETE FROM auth_rate_limit_events
            WHERE arle_created_at < CURRENT_TIMESTAMP - INTERVAL '24 hours'
        """))
        await db.execute(text("""
            DELETE FROM auth_login_locks
            WHERE all_locked_until < CURRENT_TIMESTAMP - INTERVAL '24 hours'
        """))
        await db.execute(text("""
            DELETE FROM user_sessions
            WHERE us_created_at < CURRENT_TIMESTAMP -
                    (CAST(:max_lifetime_days AS DOUBLE PRECISION) * INTERVAL '1 day')
               OR us_last_used_at < CURRENT_TIMESTAMP -
                    (CAST(:idle_days AS DOUBLE PRECISION) * INTERVAL '1 day')
               OR (us_revoked_at IS NOT NULL AND us_revoked_at < CURRENT_TIMESTAMP - INTERVAL '30 days')
        """), {
            "max_lifetime_days": settings.session_max_lifetime_days,
            "idle_days": settings.session_idle_days,
        })
        await db.commit()
        return succeeded.rowcount, dead.rowcount, cancelled.rowcount, auth_events.rowcount


async def run() -> None:
    logger.info("Email retention cleanup worker started")
    heartbeat_task = asyncio.create_task(heartbeat_forever("email-cleanup"))
    try:
        while True:
            succeeded, dead, cancelled, auth_events = await cleanup_once()
            if succeeded or dead or cancelled or auth_events:
                logger.info(
                    "Cleanup deleted %s succeeded jobs, %s dead jobs, %s cancelled jobs, and %s auth events",
                    succeeded, dead, cancelled, auth_events,
                )
            await asyncio.sleep(settings.email_cleanup_interval_seconds)
    finally:
        await stop_heartbeat(heartbeat_task)
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
