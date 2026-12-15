"""Small, bounded Prometheus metrics for each API replica.

Only route templates, methods, and status codes become labels. Request paths,
accounts, emails, device IDs, and object keys never enter metric labels.
"""

from collections import defaultdict
from threading import Lock

from sqlalchemy import text

from app.infrastructure.database import AsyncSessionLocal

LATENCY_BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_lock = Lock()
_requests: dict[tuple[str, str, int], int] = defaultdict(int)
_latency: dict[tuple[str, str], list[float]] = defaultdict(
    lambda: [0.0] * (len(LATENCY_BUCKETS) + 2)
)
_auth: dict[tuple[str, str], int] = defaultdict(int)
_rate_limits: dict[str, int] = defaultdict(int)


def label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def observe_request(method: str, route: str, status_code: int, duration: float) -> None:
    """Record one response using a known route template, never a raw URL."""
    route = route if route.startswith("/") else "unmatched"
    method = method if method in {"GET", "POST", "PUT", "PATCH", "DELETE"} else "OTHER"
    duration = max(0.0, duration)
    with _lock:
        _requests[(method, route, status_code)] += 1
        sample = _latency[(method, route)]
        for index, bound in enumerate(LATENCY_BUCKETS):
            if duration <= bound:
                sample[index] += 1
        sample[len(LATENCY_BUCKETS)] += duration
        sample[len(LATENCY_BUCKETS) + 1] += 1
        if route.startswith("/auth/"):
            outcome = (
                "rate_limited" if status_code == 429 else
                "success" if status_code < 400 else
                "rejected" if status_code < 500 else "error"
            )
            _auth[(route, outcome)] += 1
        if status_code == 429:
            _rate_limits[route] += 1


def render_request_metrics() -> list[str]:
    with _lock:
        requests = dict(_requests)
        latency = {key: value.copy() for key, value in _latency.items()}
        auth = dict(_auth)
        rate_limits = dict(_rate_limits)
    lines = [
        "# HELP ml_flower_http_requests_total API responses by route template and status.",
        "# TYPE ml_flower_http_requests_total counter",
    ]
    for (method, route, status_code), count in sorted(requests.items()):
        lines.append(
            f'ml_flower_http_requests_total{{method="{method}",route="{label(route)}",status="{status_code}"}} {count}'
        )
    lines.extend([
        "# HELP ml_flower_http_request_duration_seconds API response duration by route template.",
        "# TYPE ml_flower_http_request_duration_seconds histogram",
    ])
    for (method, route), sample in sorted(latency.items()):
        labels = f'method="{method}",route="{label(route)}"'
        for index, bound in enumerate(LATENCY_BUCKETS):
            lines.append(f'ml_flower_http_request_duration_seconds_bucket{{{labels},le="{bound:g}"}} {int(sample[index])}')
        lines.append(f'ml_flower_http_request_duration_seconds_bucket{{{labels},le="+Inf"}} {int(sample[-1])}')
        lines.append(f'ml_flower_http_request_duration_seconds_sum{{{labels}}} {sample[-2]}')
        lines.append(f'ml_flower_http_request_duration_seconds_count{{{labels}}} {int(sample[-1])}')
    lines.extend([
        "# HELP ml_flower_auth_events_total Authentication responses by outcome.",
        "# TYPE ml_flower_auth_events_total counter",
    ])
    for (route, outcome), count in sorted(auth.items()):
        lines.append(f'ml_flower_auth_events_total{{route="{label(route)}",outcome="{outcome}"}} {count}')
    lines.extend([
        "# HELP ml_flower_rate_limit_events_total HTTP 429 responses by route.",
        "# TYPE ml_flower_rate_limit_events_total counter",
    ])
    for route, count in sorted(rate_limits.items()):
        lines.append(f'ml_flower_rate_limit_events_total{{route="{label(route)}"}} {count}')
    return lines


async def record_operational_failure(area: str, operation: str) -> None:
    """Best-effort durable failure count shared by API and worker processes."""
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                INSERT INTO operational_failure_counters (ofc_area, ofc_operation, ofc_total)
                VALUES (:area, :operation, 1)
                ON CONFLICT (ofc_area, ofc_operation) DO UPDATE
                SET ofc_total = operational_failure_counters.ofc_total + 1
            """), {"area": area, "operation": operation})
            await db.commit()
    except Exception:
        # A monitoring write must never mask the original storage error.
        pass
