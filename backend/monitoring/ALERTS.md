# Local alert settings

This describes the alert configuration currently loaded by the local Compose
stack. The executable settings are in [alerts.yml](alerts.yml),
[prometheus.yml](prometheus.yml), and [alertmanager.yml](alertmanager.yml).
These are demonstration thresholds, not production alert policy.

## Collection and notification

- Prometheus scrapes `api1:8000` and `api2:8000` every **15 seconds** and
  evaluates the rules every **15 seconds**.
- A rule must stay true for its **For** period below before it fires.
- Alertmanager groups notifications by `alertname`, waits **15 seconds** before
  the first notification, sends updates no more often than **every 5 minutes**,
  and repeats an unchanged firing alert **every 4 hours**.
- Alertmanager sends email through local Mailpit (`mailpit:1025`) from
  `monitoring@example.com` to `alerts@example.com`. Resolved notifications are
  enabled. Mailpit is local; it does not deliver these messages to the internet.
- Metrics and monitoring ports are intended for local development. nginx
  returns 404 for `/metrics`; Prometheus scrapes the API containers directly.

## Active rules

| Alert | Severity | Fires when | For |
| --- | --- | --- | --- |
| `PetalAPIDown` | Critical | Either API replica's Prometheus target is down. | 2 min |
| `PetalDatabaseUnavailable` | Critical | The API reports `ml_flower_database_up = 0`. | 1 min |
| `PetalWorkerStale` | Warning | A worker heartbeat is older than **120 seconds** or absent (`-1`). | 2 min |
| `PetalEmailDeadJobs` | Warning | At least one email job is in the `dead` state. | 2 min |
| `PetalEmailQueueDelayed` | Warning | The oldest due email job is older than **300 seconds**. | 2 min |
| `PetalEmailProviderRateLimits` | Warning | More than **5** provider rate-limit responses occur within **10 minutes**. | 1 min |
| `PetalStaleUploads` | Warning | The oldest `uploading` photo is older than **1,200 seconds**. | 2 min |
| `PetalThumbnailBacklog` | Warning | The oldest due thumbnail job is older than **1,200 seconds**. | 2 min |
| `PetalImageFailures` | Warning | At least one photo is in `failed` or `thumbnail_failed` state. | 2 min |
| `PetalClassificationFailures` | Warning | At least one classification job is in terminal `failed` state. | 2 min |
| `PetalDeletionBacklog` | Warning | The oldest deletion tombstone is older than **1,200 seconds**, or more than **20** deletion jobs exist. | 2 min |
| `PetalR2Failures` | Warning | More than **5** R2 operation failures occur within **10 minutes**. | 1 min |
| `PetalAPIErrorRate` | Warning | More than **5%** of API responses are 5xx over a **5-minute** rate window. | 5 min |

Worker age covers email delivery, email cleanup, upload recovery, thumbnail,
photo deletion, and classification. The provider and R2 counters are shared by
both API replicas, so their alert queries take the maximum per provider or
operation before totaling events. The API error-rate rule has no minimum-traffic
gate; a single error can matter during a quiet local demo.

## Open and test

From `backend/`, start the stack if needed:

```bash
docker compose up -d --build
```

1. Open [Grafana](http://127.0.0.1:3000) and select **Dashboards → Petal →
   Petal operations**. The local default sign-in is `admin` / `local-demo-only`,
   unless `GRAFANA_ADMIN_PASSWORD` is set in `backend/.env`.
2. Open [Prometheus targets](http://127.0.0.1:9090/targets). Both `api1:8000`
   and `api2:8000` should show **UP**. Open
   [Prometheus rules](http://127.0.0.1:9090/rules) to see all 13 rules and
   [alerts](http://127.0.0.1:9090/alerts) to inspect their current states.
3. Open [Alertmanager](http://127.0.0.1:9093) for firing alerts and
   [Mailpit](http://127.0.0.1:8025) for local notification emails.

To test notification delivery without stopping the app, post a synthetic alert
to the local Alertmanager API:

```bash
curl -fsS -X POST http://127.0.0.1:9093/api/v2/alerts \
  -H 'Content-Type: application/json' \
  --data '[{"labels":{"alertname":"PetalMonitoringSmoke","severity":"info"},"annotations":{"summary":"Local monitoring smoke test"}}]'
```

After the 15-second group wait, look for `PetalMonitoringSmoke` in Mailpit.
This tests Alertmanager's local notification route; it does not test a
Prometheus rule condition. The smoke alert expires automatically if it is not
resent. A synthetic notification was delivered successfully on 2026-12-01.

For changes to these rules, edit the YAML source, run
`docker compose restart prometheus alertmanager` from `backend/`, and check the
rules and targets again. Grafana's dashboard is provisioned from
`grafana/dashboards/petal-operations.json`.
