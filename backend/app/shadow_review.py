"""Loopback-only operator interface for paired model results."""

import secrets
from contextlib import asynccontextmanager
from datetime import date
from html import escape
from typing import Annotated
from urllib.parse import urlencode

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.infrastructure.database import engine, get_db
from app.services.object_storage import ObjectStorageConfigurationError, download_object

PAGE_SIZE = 25
OUTCOMES = {
    "label": "Different top labels",
    "recognition": "Different recognition decisions",
    "agreement": "Agreement",
    "queued": "Queued",
    "processing": "Processing",
    "failed": "Failed",
    "cancelled": "Cancelled",
}
OUTCOME_SQL = """
    CASE WHEN job.status <> 'completed' THEN job.status
         WHEN job.champion_result->>'recognition_status' IS DISTINCT FROM
              job.challenger_result->>'recognition_status' THEN 'recognition'
         WHEN job.champion_result #>> '{predictions,0,class_name}' IS DISTINCT FROM
              job.challenger_result #>> '{predictions,0,class_name}' THEN 'label'
         ELSE 'agreement' END
"""
REVIEWABLE_PHOTO = "photo.up_status IN ('uploaded', 'thumbnail_failed')"
STYLES = """
:root{color-scheme:light;--surface:#fffdf6;--ink:#172821;--muted:#4e6258;
--line:#c8d3c7;--mark:#9b421e}
*{box-sizing:border-box} body{margin:0;background:var(--surface);color:var(--ink);
font:1rem/1.5 system-ui,sans-serif}
main{width:min(76rem,100%);margin:auto;padding:clamp(1rem,4vw,3rem)}
h1,h2{font-family:Georgia,serif;line-height:1.15}
h1{font-size:clamp(2rem,4vw,3.25rem);margin:.3em 0}
h2{font-size:1.35rem;margin:.5em 0} p{max-width:70ch}
a{color:inherit;text-underline-offset:.2em}
:focus-visible{outline:2px solid var(--mark);outline-offset:3px}
.quiet{color:var(--muted)} .delta{color:var(--mark);font-weight:600}
form,nav{display:flex;flex-wrap:wrap;gap:.8rem;margin:1.5rem 0;align-items:end}
label{display:grid;gap:.2rem;font-size:.9rem}
input,select,button{font:inherit;background:var(--surface);color:var(--ink);
border:1px solid var(--line);border-radius:.2rem;padding:.45rem;max-width:100%}
input[type=text]{width:13rem} button{cursor:pointer;background:var(--ink);color:var(--surface)}
.table-scroll{overflow:auto} table{width:100%;border-collapse:collapse;min-width:42rem}
td,th{padding:.75rem;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}
td small{display:block;color:var(--muted)} td:nth-child(3),td:nth-child(4){width:23%}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));
gap:1.5rem} .pair section{border-top:1px solid var(--line);overflow-wrap:anywhere}
time{font-variant-numeric:tabular-nums}
figure{margin:1.5rem 0} img{max-width:min(100%,24rem);height:auto}
"""

basic = HTTPBasic(auto_error=False)


def require_operator(credentials: Annotated[HTTPBasicCredentials | None, Depends(basic)]) -> None:
    username, password = settings.shadow_review_username, settings.shadow_review_password
    if not username or not password:
        raise HTTPException(503, "Configure the dedicated review credentials.")
    if credentials is not None:
        valid_user = secrets.compare_digest(credentials.username.encode(), username.encode())
        valid_password = secrets.compare_digest(credentials.password.encode(), password.encode())
        if valid_user and valid_password:
            return
    raise HTTPException(401, "Operator credentials required.", headers={"WWW-Authenticate": "Basic realm=\"Model review\""})


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
              dependencies=[Depends(require_operator)])


@app.middleware("http")
async def private_response(request: Request, call_next):
    response = await call_next(request)
    response.headers.update({
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                                   "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        "X-Content-Type-Options": "nosniff",
    })
    return response


def page(title: str, content: str) -> str:
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><style>{STYLES}</style><main><h1>{escape(title)}</h1>{content}</main></html>"""


def result_summary(run: str, result: dict | None) -> str:
    run_name = f"<small>{escape(run)}</small>"
    if result is None:
        return "—" + run_name
    predictions = result["predictions"]
    label = escape(predictions[0]["class_name"]) if predictions else "—"
    latency = result.get("inference_time_ms")
    inference = f" · {float(latency):,.0f} ms" if latency is not None else ""
    decision = escape(result["recognition_status"].replace("_", " "))
    return f"{label}<small>{decision}{inference}</small>{run_name}"


def review_row(row) -> str:
    outcome = row["outcome"]
    style = "delta" if outcome in {"label", "recognition", "failed"} else "quiet"
    date_text = row["created_at"].strftime("%Y-%m-%d %H:%M")
    return f"""<tr><td><a href="/cases/{row['id']}">#{row['id']}</a>
<small><time datetime="{row['created_at'].isoformat()}">{date_text}</time></small></td>
<td class="{style}">{OUTCOMES[outcome]}</td>
<td>{result_summary(row['champion_run'], row['champion_result'])}</td>
<td>{result_summary(row['challenger_run'], row['challenger_result'])}</td></tr>"""


@app.get("/", response_class=HTMLResponse)
async def review(
    db: Annotated[AsyncSession, Depends(get_db)],
    champion: Annotated[str, Query(max_length=250)] = "",
    challenger: Annotated[str, Query(max_length=250)] = "",
    since: date | None = None,
    through: date | None = None,
    outcome: str = "",
    number: Annotated[int, Query(alias="page", ge=1, le=100_000)] = 1,
) -> str:
    if outcome and outcome not in OUTCOMES:
        raise HTTPException(422, "Unknown outcome.")
    if since and through and since > through:
        raise HTTPException(422, "The start date must precede the end date.")
    filters = {
        "champion": (champion, "job.champion_run = :champion"),
        "challenger": (challenger, "job.challenger_run = :challenger"),
        "since": (since, "job.created_at >= (CAST(CAST(:since AS date) AS timestamp) AT TIME ZONE 'UTC')"),
        "through": (through, "job.created_at < ((CAST(:through AS date) + INTERVAL '1 day') AT TIME ZONE 'UTC')"),
        "outcome": (outcome, f"({OUTCOME_SQL}) = :outcome"),
    }
    active = {key: value for key, (value, _) in filters.items() if value}
    clauses = [REVIEWABLE_PHOTO] + [clause for value, clause in filters.values() if value]
    rows = (await db.execute(text(f"""
        SELECT job.id, job.created_at, job.champion_run, job.challenger_run,
               job.champion_result, job.challenger_result, {OUTCOME_SQL} AS outcome
        FROM shadow_classification_jobs job JOIN users_photos photo ON photo.up_id = job.photo_id
        WHERE {" AND ".join(clauses)}
        ORDER BY job.created_at DESC, job.id DESC LIMIT :limit OFFSET :offset
    """), {**active, "limit": PAGE_SIZE + 1, "offset": (number - 1) * PAGE_SIZE})).mappings().all()
    options = '<option value="">All outcomes</option>' + "".join(
        f'<option value="{key}" {"selected" if key == outcome else ""}>{label}</option>'
        for key, label in OUTCOMES.items()
    )
    navigation = [
        f'<a href="/?{escape(urlencode({**active, "page": target}))}">{label}</a>'
        for visible, target, label in (
            (number > 1, number - 1, "Previous page"),
            (len(rows) > PAGE_SIZE and number < 100_000, number + 1, "Next page"),
        ) if visible
    ]
    results = "".join(review_row(row) for row in rows[:PAGE_SIZE])
    table = f"""<div class="table-scroll" tabindex="0" role="region" aria-label="Prediction comparisons">
<table><thead><tr><th scope="col">Case · UTC</th><th scope="col">Outcome</th>
<th scope="col">Champion</th><th scope="col">Challenger</th></tr></thead><tbody>{results}</tbody></table></div>"""
    return page("Model review", f"""
<p class="quiet">Compare the predictions made on the same photo. Only the champion result is shown to users.</p>
<form method="get" action="/">
<label>Champion run<input name="champion" type="text" value="{escape(champion)}"></label>
<label>Challenger run<input name="challenger" type="text" value="{escape(challenger)}"></label>
<label>From date (UTC)<input name="since" type="date" value="{since or ''}"></label>
<label>Through date (UTC)<input name="through" type="date" value="{through or ''}"></label>
<label>Outcome<select name="outcome">{options}</select></label>
<button type="submit">Apply filters</button><a href="/">Reset</a></form>
{table if rows else '<p>No comparisons match these filters.</p>'}
{'<nav aria-label="Result pages">' + ''.join(navigation) + '</nav>' if navigation else ''}""")


def result_detail(title: str, run: str, result: dict | None) -> str:
    body = "<p>No prediction recorded.</p>"
    if result is not None:
        latency = result.get("inference_time_ms")
        energy, cutoff = result.get("energy_score"), result.get("energy_threshold")
        latency_text = f"{float(latency):,.1f} ms" if latency is not None else "Unavailable"
        energy_text = f"{float(energy):.4f} / {float(cutoff):.4f}" if energy is not None and cutoff is not None else "Unavailable"
        predictions = "".join(
            f"<li>{escape(item['class_name'])} · {float(item['confidence']):.1%}</li>"
            for item in result["predictions"]
        )
        decision = escape(result["recognition_status"].replace("_", " "))
        body = f"""<dl><dt>Recognition</dt><dd>{decision}</dd><dt>Inference time</dt><dd>{latency_text}</dd>
<dt>Energy score / cutoff</dt><dd>{energy_text}</dd></dl>
{'<ol>' + predictions + '</ol>' if predictions else '<p>No labels returned.</p>'}"""
    return f"<section><h2>{title}</h2><p class=\"quiet\">{escape(run)}</p>{body}</section>"


@app.get("/cases/{case_id}", response_class=HTMLResponse)
async def case(case_id: int, db: Annotated[AsyncSession, Depends(get_db)]) -> str:
    row = (await db.execute(text(f"""
        SELECT job.champion_run, job.challenger_run, job.champion_result, job.challenger_result,
               job.error_reason, photo.up_thumbnail_object_key IS NOT NULL AS has_thumbnail, {OUTCOME_SQL} AS outcome
        FROM shadow_classification_jobs job JOIN users_photos photo ON photo.up_id = job.photo_id
        WHERE job.id = :id AND {REVIEWABLE_PHOTO}
    """), {"id": case_id})).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Case unavailable.")
    preview = (f'<figure><img src="/cases/{case_id}/thumbnail" alt="Submitted plant photo"></figure>'
               if row["has_thumbnail"] else '<p class="quiet">Thumbnail unavailable.</p>')
    reason = f"<p>{escape(row['error_reason'])}</p>" if row["error_reason"] else ""
    return page(f"Case #{case_id}", f"""<p><a href="/">All comparisons</a></p>
<p class="delta">{OUTCOMES[row['outcome']]}</p>{reason}
<div class="pair">{result_detail('Champion', row['champion_run'], row['champion_result'])}
{result_detail('Challenger', row['challenger_run'], row['challenger_result'])}</div>{preview}""")


@app.get("/cases/{case_id}/thumbnail")
async def thumbnail(case_id: int, db: Annotated[AsyncSession, Depends(get_db)]) -> Response:
    lookup = text(f"""
        SELECT photo.up_thumbnail_object_key
        FROM shadow_classification_jobs job JOIN users_photos photo ON photo.up_id = job.photo_id
        WHERE job.id = :id AND {REVIEWABLE_PHOTO}
    """)
    key = (await db.execute(lookup, {"id": case_id})).scalar_one_or_none()
    await db.rollback()
    if not key:
        raise HTTPException(404, "Thumbnail unavailable.")
    try:
        image = await download_object(key)
    except (OSError, BotoCoreError, ClientError, ObjectStorageConfigurationError):
        raise HTTPException(404, "Thumbnail unavailable.") from None
    if (await db.execute(lookup, {"id": case_id})).scalar_one_or_none() != key:
        raise HTTPException(404, "Thumbnail unavailable.")
    return Response(image, media_type="image/webp")
