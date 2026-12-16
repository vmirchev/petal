# ML Flower Backend

FastAPI project scaffold with Postgres and nginx load balancing.

## Services

- `nginx`: local entrypoint on `http://localhost:8080`
- `api1`, `api2`: FastAPI app instances behind nginx
- `email-worker`: claims and sends due PostgreSQL email jobs
- `thumbnail-worker`: creates private WebP thumbnails for uploaded photos
- `photo-deletion-worker`: asynchronously and permanently removes queued photo objects from R2
- `ml-api`: private ONNX inference service using the [default 23-class SigLIP2 bundle](../ml_api/README.md#prepare-a-model-bundle)
- `classification-worker`: classifies stored originals after thumbnail processing and saves results
- `postgres`: Postgres database on `localhost:5432`
- `pgadmin`: PostgreSQL management UI on `http://localhost:5050`
- `mailpit`: local development email inbox on `http://localhost:8025`

## Run

The [project quickstart](../README.md#run-it-locally) starts the complete browser
demo with local object storage. For the R2-backed stack, create `.env` from
`.env.example` if needed and configure R2 and private image delivery in it.
The example selects the published demo bundle. Follow the [bundle download guide](../ml_api/README.md#download-the-demo-bundle)
to install it. If you already have a `.env` file, copy the `ML_MODEL_BUNDLE`
setting from `.env.example` to use that release. From `backend/`, run:

```bash
docker compose up --build
```

Then open:

- API: `http://localhost:8080`
- Health check: `http://localhost:8080/health`
- Database check: `http://localhost:8080/db-check`
- FastAPI docs: `http://localhost:8080/docs`
- pgAdmin: `http://localhost:5050`
- Mailpit inbox: `http://localhost:8025`

To stop the local browser demo and retain its data, run from `backend/`:

```bash
docker compose -p petal-local --env-file .env.local-demo \
  -f docker-compose.yml -f docker-compose.local.yml down
```

## Database migrations

Alembic owns the database schema. `docker compose up` runs `alembic upgrade head`
once through the `migrate` service before API replicas and workers start.

To run migrations explicitly before starting the full stack, from the `backend/`
directory run:

```bash
docker compose build migrate
docker compose run --rm migrate
docker compose up -d
```

Building `migrate` first ensures it contains the latest revision. The migration
command starts PostgreSQL if needed and applies every pending revision. It is safe
to run again when the database is already at the current revision.

The original MVP schema is the `0001_initial` baseline. To adopt Alembic for
an existing development database created before Alembic, mark its already-present
schema as that baseline once (this does not alter data):

```bash
docker compose run --rm migrate alembic stamp 0001_initial
```

For a fresh database, run `docker compose up --build`; the migration service
creates the full schema automatically.

## Backend tests

Run the unit tests and isolated PostgreSQL integration tests from `backend/`:

```bash
docker compose -f docker-compose.test.yml run --build --rm tests
docker compose -f docker-compose.test.yml down
```

The test Compose project uses its own `flower_test` database and publishes no
ports. Integration tests refuse to reset any database with a different name.
They exercise auth limits, lockouts, concurrent verification, session expiry and
revocation, email lease recovery, photo ownership and pagination, thumbnail and
deletion recovery, classification leases, retries, cancellation, and stored
results. Storage and inference calls are outside this suite.

### Live R2 lifecycle test

With the normal stack running and its R2 and private image delivery settings
configured, run this from `backend/`:

```bash
docker compose exec -T -e RUN_LIVE_R2_LIFECYCLE=1 api1 python - < tests/live_r2_lifecycle.py
```

This creates a unique test account and generated JPEG, then checks upload,
thumbnail creation, completed classification, listing, deletion, R2 absence of
the original and thumbnail, and deletion-tombstone closure. It removes the test
account after cleanup. The default timeout is four minutes; set
`R2_LIFECYCLE_TIMEOUT_SECONDS` in the container to change it. If cleanup cannot
finish, the script prints the test user and photo IDs so the failure can be
investigated. It does not reset the database or touch existing accounts. The
live test passed on 2026-11-30.

Run the same check against the local demo from `backend/`:

```bash
docker exec -i -e RUN_LIVE_R2_LIFECYCLE=1 petal-local-api1-1 \
  python - < tests/live_r2_lifecycle.py
```

In the local demo, it also checks signed originals and thumbnails, rejects
expired and altered signatures, and checks that deleted images stop resolving.

## Sessions

Each successful code verification rotates the session for the same account and
`X-Device-Id`; sessions on other devices stay active. The browser client keeps
its device ID across sign-outs. `GET /auth/sessions` lists active sessions.
`POST /auth/sessions/{session_id}/revoke` signs out one owned session, and
`POST /auth/sessions/revoke-others` signs out every session except the current
one. Clients retain their local token if sign-out fails, so the session can be
retried or revoked later.

## Cloudflare R2 image uploads

`POST /photos` accepts an authenticated multipart form field named `file`. It
validates JPEG, PNG, and WebP bytes, uploads the object to R2, and stores the
object metadata in `users_photos`. Configure the following values in local
`.env` or deployment secrets:

```env
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_ACCESS_KEY_ID=<r2-access-key-id>
R2_SECRET_ACCESS_KEY=<r2-secret-access-key>
R2_BUCKET=<bucket-name>
IMAGE_CDN_BASE_URL=https://cdn.example.com
IMAGE_CDN_SIGNING_KEY=<long-random-shared-secret>
IMAGE_CDN_URL_TTL_SECONDS=300
```

Before an original is stored, the API applies its EXIF orientation and re-encodes
it without EXIF metadata. This prevents location and other camera metadata from
being retained in R2: the service should not process personal data it does not
intentionally collect or understand. For image-specific metadata, PostgreSQL
retains only the operational attributes needed by the service—MIME type, stored
byte size, pixel width, and pixel height—rather than the client-provided
original filename.

`GET /photos` returns only the authenticated account's photos, with a short-lived
signed URL such as `https://cdn.example.com/users/...`. The object-key-shaped path
is not secret; access depends on the signature and expiry. It never exposes a raw
R2 URL. Keep the bucket private and configure the CDN/edge worker to
validate `signature = base64url(HMAC-SHA256(IMAGE_CDN_SIGNING_KEY, object_key +
"\\n" + expires))`, rejecting missing, invalid, or expired signatures before it
fetches from R2. Defaults limit uploads to 10 MiB and 20 megapixels. Configure
`IMAGE_MAX_UPLOAD_BYTES` and `IMAGE_MAX_PIXELS` to change those limits.

### Per-user upload quotas

New upload reservations enforce four limits across all API replicas. The default
limits are 100 retained photos, 500 MiB of retained original-image bytes, 20
upload reservations per UTC day, and 3 concurrent image-work items. Configure
them with `IMAGE_USER_MAX_PHOTO_COUNT`, `IMAGE_USER_MAX_STORAGE_BYTES`,
`IMAGE_USER_MAX_UPLOADS_PER_DAY`, and `IMAGE_USER_MAX_CONCURRENT_WORK`.

Photo-count and storage quotas include every non-deleted photo, including one
being deleted until its R2 cleanup succeeds. Concurrent image work is a photo
in `uploading`, `pending`, or `processing`; it is released when thumbnail work
finishes or fails. Retrying the same idempotency key does not consume another
daily reservation or concurrent-work slot.

### Idempotent uploads

Every `POST /photos` request must include an `Idempotency-Key` header (up to
128 characters). Clients must keep the same key when retrying the same image;
the Android client retries immediately, after 3 seconds, and after 6 seconds.

The API stores a reservation keyed by `(user_id, idempotency_key)` before it
writes to R2. The reservation contains the generated object key, an SHA-256
digest of the image bytes, and an `uploading` status. Therefore, retries behave
as follows:

- Same user, key, and image bytes: retry the reserved R2 object key if it is
  still uploading, or return the original successful photo response if it has
  already completed. This covers a committed upload whose HTTP response was
  lost.
- Same user and key, but different image bytes: return `409 Conflict` rather
  than associating the request with the original image.
- Different users: keys are independent.

Do not generate a new idempotency key merely because a request times out: use a
new key only for a new user-intended upload.

### Thumbnail processing

After the original object is safely written to R2, its record moves from
`uploading` to `pending`. The `thumbnail-worker` claims pending records, marks
them `processing`, creates a WebP thumbnail in R2, saves the thumbnail object
key, and marks the record `uploaded`. This ensures later classification only
starts after the original and thumbnail are both ready. A worker crash leaves a
`processing` record that is reclaimed after
`IMAGE_THUMBNAIL_PROCESSING_STALE_AFTER_SECONDS` (15 minutes by default).

Configure thumbnail output with:

```env
IMAGE_THUMBNAIL_MAX_DIMENSION=320
IMAGE_THUMBNAIL_WEBP_QUALITY=82
IMAGE_THUMBNAIL_WORKER_POLL_SECONDS=1
IMAGE_THUMBNAIL_RETRY_BASE_SECONDS=30
IMAGE_THUMBNAIL_RETRY_MAX_SECONDS=3600
IMAGE_THUMBNAIL_MAX_ATTEMPTS=5
```

Thumbnail failures are retried with exponential backoff (30 seconds, 60 seconds,
2 minutes, and so on, capped at one hour by default). After five failed attempts
by default, the photo is retained with status `thumbnail_failed`; `GET /photos`
exposes that terminal state and continues to provide its private original URL.

`GET /photos` provides `thumbnail_url` once it is ready; clients fall back to
the private original URL while the thumbnail is pending. The thumbnail worker
marks exhausted retries `thumbnail_failed`, which remains monitorable in
`users_photos` and is returned as the photo status.

`GET /photos` uses descending cursor pagination. Request `limit` (1–100; 50 by
default) and pass the returned opaque `next_cursor` as `cursor` to fetch the
next page. A page has no `next_cursor` when it is the final page.

### Permanent photo deletion

`DELETE /photos/{photo_id}` is authenticated and returns `202 Accepted` only
after PostgreSQL has changed the caller's photo row to `deleting`. Deleting
photos are immediately excluded from `GET /photos`; the Android client asks for
confirmation before sending this irreversible request.

`DELETE` also creates a temporary `photo_deletion_jobs` tombstone in the same
transaction. The worker leases that job, removes the original and both recorded
and deterministic thumbnail keys from R2, then removes the photo row. It keeps
the tombstone for a second pass. Thumbnail claims are recorded separately, so
the second pass waits for an active claim to finish or for its one-hour settling
window to expire. A deletion during the original upload also gets a one-hour
settling window. It then deletes the keys again, checks that R2 reports each
key absent, and removes the tombstone and claim records. R2 failures retain the
job and retry with exponential backoff, capped at one hour. Configure this with:

```env
IMAGE_DELETION_PROCESSING_STALE_AFTER_SECONDS=900
IMAGE_DELETION_VERIFICATION_DELAY_SECONDS=60
IMAGE_THUMBNAIL_ATTEMPT_SETTLE_SECONDS=3600
IMAGE_DELETION_WORKER_POLL_SECONDS=1
IMAGE_DELETION_RETRY_BASE_SECONDS=30
IMAGE_DELETION_RETRY_MAX_SECONDS=3600
```

The tombstone is a cleanup record, not a permanent audit record. A worker still
writing after the configured settling window could create an object after the
final absence check; size the window above the longest possible thumbnail
attempt and keep R2 request timeouts bounded. The end-to-end R2 lifecycle test
remains to be run against a test bucket.

## Photo classification

New uploads create a durable `classification_jobs` row in the same transaction as
the photo reservation. Existing photos are intentionally not queued. The
classification worker waits until the original is uploaded and thumbnail work
has completed (or exhausted its retries), downloads the private original from
R2, and calls the `ml-api` service on the internal Compose network. It stores
the top predictions and model architecture/run in `photo_classifications`.

`GET /photos` includes `classification_status`, `classification_model`, and
`predictions` on each photo. `GET /photos/{id}/classification` is a small status
endpoint for Android polling. Statuses are `queued`, `processing`, `completed`,
`failed`, `not_classified` (older photos), or `upload_failed`. After transient
errors the worker retries with capped exponential backoff; after five attempts
it leaves a terminal `failed` state. The owner may call
`POST /photos/{id}/classification/retry` to queue another attempt.

Both responses also include `cat_toxicity` for a completed, recognized top
prediction. It contains `plant_name`, `finding` (`known_risk`,
`reported_non_toxic`, or `unknown`), dated evidence summaries, and source URLs.
It is `null` for an unrecognized image, an older result without unknown
screening, or unfinished classification. The catalog is bundled from
`toxicity/findings.json` into `app/data/toxicity_findings.json` by
`python3 toxicity/add_aspca_findings.py` at the repository root. Rebuild the
backend image after a catalog update.

Deleting a photo cascades to its classification job and result. A completed
result stays attached to the model version that produced it; replacing the
model bundle affects only future work. Recreate `ml-api` after changing the
bundle selection, since the model loads at startup. The ML API has no published port in
the backend Compose stack.

Configuration: `CLASSIFICATION_WORKER_POLL_SECONDS`,
`CLASSIFICATION_LEASE_SECONDS`, `CLASSIFICATION_MAX_ATTEMPTS`,
`CLASSIFICATION_RETRY_BASE_SECONDS`, and
`CLASSIFICATION_RETRY_MAX_SECONDS`.

### Evaluate a challenger

1. [Prepare and validate the challenger bundle](../ml_api/README.md#prepare-a-model-bundle)
   in its own directory under `ml_api/models/`. See the ML API README's
   [Run with Docker](../ml_api/README.md#run-with-docker) section for instructions
   to download the published bundle from Hugging Face. Keep the complete bundle
   together, including `model.onnx.data` when present and the calibrated
   `energy_config.json`. Use the same directory unchanged if you later promote it.
2. From `backend/`, set `SHADOW_CHALLENGER_BUNDLE` to the bundle directory path
   relative to `ml_api/models/`, for example `pipeline/releases/20261215T115750Z-df59b9cb`.
   Set `SHADOW_CHALLENGER_RUN` to the `source_run_name` in the bundle's
   `metadata.json`. Older bundles may use `model_metadata.json`.
   Set dedicated `SHADOW_REVIEW_USERNAME` and `SHADOW_REVIEW_PASSWORD` credentials.
   The production champion must also have a named run.
3. Keep `SHADOW_SAMPLE_PERCENT=0` while starting the stack. The first rollout
   builds both shared images and applies the database migration.

   ```bash
   docker compose up -d --build
   docker compose --profile shadow up -d ml-api-challenger shadow-worker shadow-review
   ```

4. Set `SHADOW_SAMPLE_PERCENT=100` in staging and recreate the admission
   service with `docker compose up -d --no-deps classification-worker`. Submit
   new test uploads. When ready for live shadowing, start at
   `SHADOW_SAMPLE_PERCENT=10` in production and recreate the same service.
   Only subsequent completed predictions are eligible.
5. Open `http://127.0.0.1:8091/` and sign in with the review credentials. On
   a remote deployment use an SSH tunnel, for example
   `ssh -L 8091:127.0.0.1:8091 <deployment-host>`. The review screen loads
   private thumbnails on case pages. Users continue to receive the champion's
   result and class list.

Watch the champion's classification queue age and inference latency during
sampling. The private metrics endpoint exposes `ml_flower_shadow_jobs`,
`ml_flower_shadow_due_oldest_age_seconds`, and the `shadow/enqueue` operational
failure count. The challenger defaults to one inference thread, one CPU, and
2 GiB of memory. Adjust its CPU and memory limits with `SHADOW_ML_CPUS` and
`SHADOW_ML_MEMORY`; adjust the worker limits with `SHADOW_WORKER_CPUS` and
`SHADOW_WORKER_MEMORY`. Paired results are retained with the photo and removed
when the photo is deleted.

To disable scoring or switch runs, set the sample rate to zero and recreate
the classification worker. Allow queued comparisons to finish, or stop the
shadow worker and cancel the remaining jobs for the old run:

```bash
docker compose --profile shadow stop shadow-worker
docker compose --profile shadow run --rm --no-deps shadow-worker \
  python -m app.workers.shadow_classification --cancel-run '<old-challenger-run>'
```

To promote, set `ML_MODEL_BUNDLE` to the evaluated bundle in `.env` and run
`docker compose up -d --no-deps --force-recreate ml-api`. Verify the run returned
by inference and the active class list from a fresh upload and
`GET /model/classes`. To roll back, restore the previous bundle selection and
recreate `ml-api` again. The review service can stay up after sampling ends.

## Interrupted image-upload recovery

An upload is first stored as `uploading` before its R2 write starts. The
`photo-upload-recovery` service checks records older than 15 minutes by default
(`IMAGE_UPLOAD_STALE_AFTER_SECONDS=900`). It uses R2 `HeadObject` to mark a
present object as `pending`, so the thumbnail worker processes it, or a missing
object as `failed`. It polls every 60
seconds by default (`IMAGE_UPLOAD_RECOVERY_POLL_SECONDS`). Failed records remain
in `users_photos` and emit a warning log so they can be monitored; inspect them
with `SELECT * FROM users_photos WHERE up_status = 'failed';`.

## Email-Code Login

The database schema is defined by Alembic revisions in `alembic/versions/`.
Create a new revision for every future schema change; do not edit the baseline
revision after it has been applied.

Request a sign-in code:

```bash
curl -X POST http://localhost:8080/auth/request-code \
  -H "Content-Type: application/json" \
  -d '{"email":"person@example.com"}'
```

The request returns once the user update and durable email job have been committed
together. The `email-worker` atomically claims due jobs from PostgreSQL with
`FOR UPDATE SKIP LOCKED` and sends them asynchronously. Its stored idempotency
key is passed to providers. Jobs are retained as `succeeded`, `dead`, or
`cancelled` records until their configured retention window expires. For local Docker development,
read the code in Mailpit at `http://localhost:8025`.

Each request increments the user's authentication-code version. It cancels older
queued or running code-email jobs, and the worker checks both that version and
the code expiry immediately before provider I/O. Cancelled jobs are retained for
seven days by default (`EMAIL_CANCELLED_JOB_RETENTION_DAYS`).

Authentication-code payloads are envelope-encrypted before they enter the job
table. The subject is generic (`Your ML Flower sign-in code`), so the code is not
shown in inbox previews. Set `EMAIL_PAYLOAD_ENCRYPTION_KEYS` from a managed secret
store in the form `v2:<base64-32-byte-key>,v1:<base64-32-byte-key>`; the first key
encrypts new jobs and retained versions decrypt in-flight jobs during rotation.
The local Compose default is development-only. Payload fields are scrubbed as soon
as a job succeeds, becomes dead, or is cancelled; a worker sees the plaintext only
in memory immediately before submitting it to a provider.
Verify it to receive a bearer token:

```bash
curl -X POST http://localhost:8080/auth/verify-code \
  -H "Content-Type: application/json" \
  -d '{"email":"person@example.com","code":"123456"}'
```

## Login abuse protection

Login-code requests and failed verifications are rate-limited across API replicas by
email, IP address, and (for mobile clients) the `X-Device-Id` header. A denied
request returns `429 Too Many Requests` with `Retry-After`, `RateLimit-Limit`,
`RateLimit-Remaining`, and `RateLimit-Reset` headers. Defaults are configurable
with the `LOGIN_CODE_*` environment variables in `docker-compose.yml`.

For a deployed environment, configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`,
`SMTP_PASSWORD`, `SMTP_STARTTLS`, `SMTP_SSL`, and `SMTP_FROM` for a real SMTP
provider. Use `SMTP_SSL=true` for implicit TLS (normally port `465`), or
`SMTP_STARTTLS=true` for STARTTLS (normally port `587`). Set a long, random
`VERIFICATION_CODE_SECRET`; changing it invalidates outstanding codes and remember
tokens.

SMTP is attempted immediately and retried after 2 and 4 seconds. A connection
refusal skips directly to the Resend fallback; all other SMTP failures use Resend
after the third failed SMTP attempt. Configure `RESEND_API_KEY` and `RESEND_FROM`
(`RESEND_FROM` must be a sender verified by Resend) to enable fallback delivery.

Every configured provider receives those three attempts for transient failures. A
permanent recipient, sender-policy, or HTTP 4xx rejection dead-letters the job
immediately and does not invoke a fallback provider. A provider `429` defers the
job until its `Retry-After` value (or `EMAIL_PROVIDER_RATE_LIMIT_DEFAULT_SECONDS`
when absent) and does not invoke a fallback provider. If every provider has a
transient failure, the durable job transactionally schedules its next attempt
after 30 seconds, then 120 seconds. A third failed job changes it to `dead`; dead-letter jobs are
retained for inspection and are never claimed again. Change this with
`EMAIL_JOB_MAX_DELIVERY_ROUNDS`, `EMAIL_JOB_RETRY_BASE_SECONDS`, and
`EMAIL_JOB_RETRY_BACKOFF_MULTIPLIER`.

Email providers implement the `EmailProvider` contract in `app/domain/email.py`.
Their delivery order is defined in `app/infrastructure/email/providers.py`: add a
provider implementation there to introduce another fallback without changing the
worker or retry policy.

SMTP does not offer a provider-enforced idempotency key. The SMTP implementation
uses a stable `Message-ID` as a deduplication signal, but for a strict duplicate
send guarantee configure an idempotent HTTP provider such as Resend. The Resend
implementation sends the durable job's idempotency key in its API request.

PostgreSQL is both the durable system of record and the delivery queue. Workers
atomically claim due jobs, renew their attempt-specific leases while sending, and
recover expired leases, so Redis is not part of the email-delivery path. Configure
the lease length and renewal cadence with `EMAIL_JOB_LEASE_SECONDS` and
`EMAIL_JOB_LEASE_RENEWAL_SECONDS`.

## Email retention

The `email-cleanup` service runs hourly. It deletes succeeded jobs after 30 days,
dead jobs after 90 days, and cancelled jobs after 7 days. Deleting a job cascades
to its provider-attempt records. Configure these windows with
`EMAIL_SUCCEEDED_JOB_RETENTION_DAYS`, `EMAIL_DEAD_JOB_RETENTION_DAYS`, and
`EMAIL_CANCELLED_JOB_RETENTION_DAYS`.

## Local monitoring

Every worker records a PostgreSQL heartbeat. Its Compose health check fails when
that heartbeat is older than `WORKER_HEALTH_MAX_AGE_SECONDS` (default 120
seconds). The API `/health` also returns `503` when the email worker is stale or
when a due email job is older than `EMAIL_DELIVERY_MAX_QUEUE_AGE_SECONDS` (default
300 seconds).

`docker compose up --build` also starts Prometheus, Alertmanager, and Grafana:

| Local page | Address | Purpose |
| --- | --- | --- |
| Grafana | `http://127.0.0.1:3000` | Provisioned **Petal operations** dashboard. Sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` (default `local-demo-only`). |
| Prometheus | `http://127.0.0.1:9090` | Scrape targets and alert rules. |
| Alertmanager | `http://127.0.0.1:9093` | Firing alerts and silences. |
| Mailpit | `http://127.0.0.1:8025` | Local alert notifications arrive at `alerts@example.com`. |

Prometheus scrapes both API replicas directly on the Compose network. The
protected `/metrics` endpoint uses the local development token
`development-metrics-only`; nginx returns 404 for this path. If you override
`METRICS_TOKEN`, update the matching credential in
[`monitoring/prometheus.yml`](monitoring/prometheus.yml). The monitoring ports
bind to loopback only. These credentials and notification settings are for
local demonstration, not public deployment.

Metrics include API request count, status and latency by route template;
authentication and HTTP 429 responses; database availability; current email,
photo, classification, and deletion work; oldest work ages; worker heartbeat
ages; and durable R2 operation failures. Labels never include request paths,
account identifiers, email addresses, device IDs, or R2 object keys. Per-API
request counters reset on replica restart; Prometheus handles counter resets.

The alert rules cover API and database outages, stale workers and uploads, dead
email jobs, provider rate-limit spikes, thumbnail and deletion backlogs, R2
failure spikes, and high API 5xx rates. They are defined in
[`monitoring/alerts.yml`](monitoring/alerts.yml), and local notifications go to
Mailpit through Alertmanager. A synthetic notification was delivered to Mailpit
on 2026-12-01. The thresholds are demonstration defaults; tune them against
real traffic before any hosted deployment. The
[current alarm settings](monitoring/ALERTS.md) list each threshold and provide
opening and testing steps.

## pgAdmin

Sign in using `PGADMIN_DEFAULT_EMAIL` and `PGADMIN_DEFAULT_PASSWORD` from `.env`.
Then add a server with:

- Host name/address: `postgres`
- Port: `5432`
- Maintenance database: `ml_flower`
- Username: `ml_flower`
- Password: the value of `POSTGRES_PASSWORD`

Use `postgres` rather than `localhost` because pgAdmin connects over the Docker Compose network.

## Local Python Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

For local Python outside Docker, set `DATABASE_URL` to a reachable Postgres instance. If you use the Compose Postgres from the host, use:

```bash
export DATABASE_URL=postgresql+asyncpg://ml_flower:change-me@localhost:5432/ml_flower
```
