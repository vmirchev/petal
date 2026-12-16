import socket
import hmac
from time import perf_counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import router as auth_router
from app.api.local_media import router as local_media_router
from app.api.model import router as model_router
from app.api.photos import router as photos_router
from app.core.config import settings
from app.infrastructure.database import check_database, engine, get_db
from app.observability import label, observe_request, render_request_metrics


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(title="ML Flower API", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(model_router)
app.include_router(photos_router)
if settings.local_image_delivery:
    app.include_router(local_media_router)


@app.middleware("http")
async def observe_http(request: Request, call_next):
    if request.url.path in {"/metrics", "/health"}:
        return await call_next(request)
    started = perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        template = getattr(route, "path", "unmatched")
        observe_request(request.method, template, status_code, perf_counter() - started)


@app.get("/")
async def root() -> dict[str, str]:
    return {
        "message": "ML Flower API is running",
        "instance": socket.gethostname(),
    }


@app.get("/health")
async def health() -> JSONResponse:
    database_ok = await check_database()
    email_status = "unavailable"
    email_detail: dict[str, float | str] = {"reason": "database unavailable"}
    if database_ok:
        try:
            async with engine.connect() as connection:
                heartbeat = await connection.execute(text("""
                    SELECT EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - wh_heartbeat_at))
                    FROM worker_heartbeats WHERE wh_worker = 'email-delivery'
                """))
                heartbeat_age = heartbeat.scalar_one_or_none()
                oldest_due = await connection.execute(text("""
                    SELECT EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(ej_created_at)))
                    FROM email_jobs
                    WHERE ej_status IN ('queued', 'retryable_failed')
                      AND ej_next_attempt_at <= CURRENT_TIMESTAMP
                """))
                due_age = oldest_due.scalar_one_or_none()
            heartbeat_seconds = float(heartbeat_age) if heartbeat_age is not None else None
            due_seconds = float(due_age) if due_age is not None else 0.0
            if heartbeat_seconds is None or heartbeat_seconds > settings.worker_health_max_age_seconds:
                email_detail = {"reason": "email worker heartbeat is stale"}
            elif due_seconds > settings.email_delivery_max_queue_age_seconds:
                email_detail = {"reason": "due email queue is delayed", "oldest_due_age_seconds": due_seconds}
            else:
                email_status = "ok"
                email_detail = {"worker_heartbeat_age_seconds": heartbeat_seconds, "oldest_due_age_seconds": due_seconds}
        except Exception:
            email_detail = {"reason": "email delivery status unavailable"}
    healthy = database_ok and email_status == "ok"
    response_status = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE

    return JSONResponse(
        status_code=response_status,
        content={
                "status": "ok" if healthy else "unhealthy",
                "database": "ok" if database_ok else "unavailable",
                "email_delivery": email_status,
                "email_delivery_detail": email_detail,
                "instance": socket.gethostname(),
            },
        )


@app.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
async def metrics(authorization: str | None = Header(default=None)) -> PlainTextResponse:
    expected = settings.metrics_token
    provided = authorization.removeprefix("Bearer ") if authorization else ""
    if not expected or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    lines = render_request_metrics()
    database_ok = await check_database()
    lines.extend([
        "# HELP ml_flower_database_up Database connection is available.",
        "# TYPE ml_flower_database_up gauge",
        f"ml_flower_database_up {int(database_ok)}",
    ])
    if not database_ok:
        return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8")
    async with engine.connect() as connection:
        attempts = (await connection.execute(text("""
            SELECT edc_provider, edc_outcome, edc_total
            FROM email_delivery_counters ORDER BY edc_provider, edc_outcome
        """))).mappings().all()
        dead_total = (await connection.execute(text("""
            SELECT COALESCE(ejc_total, 0) FROM email_job_counters WHERE ejc_status = 'dead'
        """))).scalar_one_or_none() or 0
        rate_limited = (await connection.execute(text("""
            SELECT eprlc_provider, eprlc_total
            FROM email_provider_rate_limit_counters ORDER BY eprlc_provider
        """))).mappings().all()
        jobs = (await connection.execute(text("""
            SELECT ej_status, COUNT(*) AS total FROM email_jobs GROUP BY ej_status ORDER BY ej_status
        """))).mappings().all()
        due_age = (await connection.execute(text("""
            SELECT COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(ej_created_at))), 0)
            FROM email_jobs WHERE ej_status IN ('queued', 'retryable_failed')
              AND ej_next_attempt_at <= CURRENT_TIMESTAMP
        """))).scalar_one()
        heartbeat_age = (await connection.execute(text("""
            SELECT EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - wh_heartbeat_at))
            FROM worker_heartbeats WHERE wh_worker = 'email-delivery'
        """))).scalar_one_or_none()
        worker_heartbeats = (await connection.execute(text("""
            SELECT wh_worker, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - wh_heartbeat_at)) AS age
            FROM worker_heartbeats
        """))).mappings().all()
        photo_states = (await connection.execute(text("""
            SELECT up_status, COUNT(*) AS total FROM users_photos GROUP BY up_status
        """))).mappings().all()
        image_ages = (await connection.execute(text("""
            SELECT
              COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(up_created_at)
                FILTER (WHERE up_status = 'uploading'))), 0) AS upload_age,
              COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(up_created_at)
                FILTER (WHERE up_status = 'pending' AND up_thumbnail_next_attempt_at <= CURRENT_TIMESTAMP))), 0) AS thumbnail_due_age,
              COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(up_processing_started_at)
                FILTER (WHERE up_status = 'processing'))), 0) AS thumbnail_processing_age
            FROM users_photos
        """))).mappings().one()
        deletion = (await connection.execute(text("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE pdj_attempts > 0) AS retry_jobs,
                   COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(pdj_created_at))), 0) AS oldest_age
            FROM photo_deletion_jobs
        """))).mappings().one()
        classification_states = (await connection.execute(text("""
            SELECT cj_status, COUNT(*) AS total FROM classification_jobs GROUP BY cj_status
        """))).mappings().all()
        classification_due_age = (await connection.execute(text("""
            SELECT COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(cj_created_at))), 0)
            FROM classification_jobs WHERE cj_status = 'queued'
              AND cj_next_attempt_at <= CURRENT_TIMESTAMP
        """))).scalar_one()
        shadow_states = (await connection.execute(text("""
            SELECT status, COUNT(*) AS total FROM shadow_classification_jobs GROUP BY status
        """))).mappings().all()
        shadow_due_age = (await connection.execute(text("""
            SELECT COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(created_at))), 0)
            FROM shadow_classification_jobs WHERE status = 'queued' AND next_attempt_at <= CURRENT_TIMESTAMP
        """))).scalar_one()
        failures = (await connection.execute(text("""
            SELECT ofc_area, ofc_operation, ofc_total FROM operational_failure_counters
            ORDER BY ofc_area, ofc_operation
        """))).mappings().all()
    lines.extend([
        "# HELP ml_flower_email_delivery_attempts_total Provider delivery attempts.",
        "# TYPE ml_flower_email_delivery_attempts_total counter",
    ])
    lines.extend(
        f'ml_flower_email_delivery_attempts_total{{provider="{label(str(row["edc_provider"]))}",outcome="{label(str(row["edc_outcome"]))}"}} {row["edc_total"]}'
        for row in attempts
    )
    lines.extend([
        "# HELP ml_flower_email_provider_rate_limited_total Provider rate-limit responses.",
        "# TYPE ml_flower_email_provider_rate_limited_total counter",
    ])
    lines.extend(
        f'ml_flower_email_provider_rate_limited_total{{provider="{label(str(row["eprlc_provider"]))}"}} {row["eprlc_total"]}'
        for row in rate_limited
    )
    lines.extend([
        "# HELP ml_flower_email_jobs_dead_total Email jobs that reached the dead-letter state.",
        "# TYPE ml_flower_email_jobs_dead_total counter",
        f"ml_flower_email_jobs_dead_total {dead_total}",
        "# HELP ml_flower_email_jobs Current email jobs by state.",
        "# TYPE ml_flower_email_jobs gauge",
    ])
    lines.extend(f'ml_flower_email_jobs{{status="{label(str(row["ej_status"]))}"}} {row["total"]}' for row in jobs)
    lines.extend([
        "# HELP ml_flower_email_due_queue_oldest_age_seconds Age of the oldest immediately due email job.",
        "# TYPE ml_flower_email_due_queue_oldest_age_seconds gauge",
        f"ml_flower_email_due_queue_oldest_age_seconds {float(due_age)}",
        "# HELP ml_flower_email_worker_heartbeat_age_seconds Age of the email worker heartbeat.",
        "# TYPE ml_flower_email_worker_heartbeat_age_seconds gauge",
        f"ml_flower_email_worker_heartbeat_age_seconds {float(heartbeat_age) if heartbeat_age is not None else -1}",
    ])
    heartbeat_ages = {str(row["wh_worker"]): float(row["age"]) for row in worker_heartbeats}
    lines.extend([
        "# HELP ml_flower_worker_heartbeat_age_seconds Age of the last worker heartbeat; -1 means absent.",
        "# TYPE ml_flower_worker_heartbeat_age_seconds gauge",
    ])
    for worker in ("email-delivery", "email-cleanup", "photo-upload-recovery", "thumbnail", "photo-deletion", "classification"):
        lines.append(f'ml_flower_worker_heartbeat_age_seconds{{worker="{worker}"}} {heartbeat_ages.get(worker, -1)}')
    lines.extend([
        "# HELP ml_flower_photos Current photos by processing state.",
        "# TYPE ml_flower_photos gauge",
    ])
    photo_counts = {str(row["up_status"]): int(row["total"]) for row in photo_states}
    for state in ("uploading", "pending", "processing", "uploaded", "completed", "failed", "thumbnail_failed", "deleting"):
        lines.append(f'ml_flower_photos{{status="{state}"}} {photo_counts.get(state, 0)}')
    lines.extend([
        "# HELP ml_flower_photo_upload_oldest_age_seconds Age of the oldest uploading photo.",
        "# TYPE ml_flower_photo_upload_oldest_age_seconds gauge",
        f'ml_flower_photo_upload_oldest_age_seconds {float(image_ages["upload_age"])}',
        "# HELP ml_flower_thumbnail_due_oldest_age_seconds Age of the oldest due thumbnail job.",
        "# TYPE ml_flower_thumbnail_due_oldest_age_seconds gauge",
        f'ml_flower_thumbnail_due_oldest_age_seconds {float(image_ages["thumbnail_due_age"])}',
        "# HELP ml_flower_thumbnail_processing_oldest_age_seconds Age of the oldest active thumbnail attempt.",
        "# TYPE ml_flower_thumbnail_processing_oldest_age_seconds gauge",
        f'ml_flower_thumbnail_processing_oldest_age_seconds {float(image_ages["thumbnail_processing_age"])}',
        "# HELP ml_flower_photo_deletion_jobs Current deletion tombstones.",
        "# TYPE ml_flower_photo_deletion_jobs gauge",
        f'ml_flower_photo_deletion_jobs {int(deletion["total"])}',
        "# HELP ml_flower_photo_deletion_retry_jobs Deletion tombstones with a failed attempt.",
        "# TYPE ml_flower_photo_deletion_retry_jobs gauge",
        f'ml_flower_photo_deletion_retry_jobs {int(deletion["retry_jobs"])}',
        "# HELP ml_flower_photo_deletion_oldest_age_seconds Age of the oldest deletion tombstone.",
        "# TYPE ml_flower_photo_deletion_oldest_age_seconds gauge",
        f'ml_flower_photo_deletion_oldest_age_seconds {float(deletion["oldest_age"])}',
        "# HELP ml_flower_classification_jobs Current classification jobs by state.",
        "# TYPE ml_flower_classification_jobs gauge",
    ])
    classification_counts = {str(row["cj_status"]): int(row["total"]) for row in classification_states}
    for state in ("queued", "processing", "completed", "failed"):
        lines.append(f'ml_flower_classification_jobs{{status="{state}"}} {classification_counts.get(state, 0)}')
    lines.extend([
        "# HELP ml_flower_classification_due_oldest_age_seconds Age of the oldest due classification job.",
        "# TYPE ml_flower_classification_due_oldest_age_seconds gauge",
        f"ml_flower_classification_due_oldest_age_seconds {float(classification_due_age)}",
        "# HELP ml_flower_shadow_jobs Current challenger jobs by state.",
        "# TYPE ml_flower_shadow_jobs gauge",
    ])
    shadow_counts = {row["status"]: int(row["total"]) for row in shadow_states}
    for state in ("queued", "processing", "completed", "failed", "cancelled"):
        lines.append(f'ml_flower_shadow_jobs{{status="{state}"}} {shadow_counts.get(state, 0)}')
    lines.extend([
        "# HELP ml_flower_shadow_due_oldest_age_seconds Age of the oldest due challenger job.",
        "# TYPE ml_flower_shadow_due_oldest_age_seconds gauge",
        f"ml_flower_shadow_due_oldest_age_seconds {float(shadow_due_age)}",
        "# HELP ml_flower_operational_failures_total External operation failures by fixed operation name.",
        "# TYPE ml_flower_operational_failures_total counter",
    ])
    lines.extend(
        f'ml_flower_operational_failures_total{{area="{label(str(row["ofc_area"]))}",operation="{label(str(row["ofc_operation"]))}"}} {row["ofc_total"]}'
        for row in failures
    )
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get("/db-check")
async def db_check(db: AsyncSession = Depends(get_db)) -> dict[str, int | str]:
    result = await db.execute(text("SELECT 1 AS value"))
    return {
        "database": "ok",
        "value": result.scalar_one(),
        "instance": socket.gethostname(),
    }
