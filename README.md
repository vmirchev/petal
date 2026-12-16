# Petal — Plant identification with cat safety context

Petal identifies a plant from a photo and shows source-backed information about
**known toxicity risk to cats**. It is a portfolio project with native Android
and server-rendered PHP clients, a FastAPI backend, asynchronous image work, and
an ONNX inference service. It is designed to run locally; no public service is
hosted from this repository.

```text
photo → plant identification → unknown-plant screening
      → cat-toxicity knowledge lookup → cautious result
```

## What it demonstrates

- **Two clients, one API:** Jetpack Compose and Material 3 on Android; PHP pages
  with responsive CSS and small JavaScript enhancements in the browser.
- **Asynchronous processing:** upload, thumbnail creation, classification, and
  deletion use durable PostgreSQL work queues rather than a long upload request.
- **Recoverable operations:** idempotent uploads, leased jobs, retries, and
  deletion tombstones handle interrupted requests and worker restarts.
- **Local observability:** Prometheus scrapes both API replicas, Grafana shows
  request and queue health, and Alertmanager sends demo alerts to Mailpit.
- **Conservative results:** the model can return “unknown”; the UI separates
  known risk, a reported non-toxic listing, and unavailable safety information.
- **Privacy-minded storage:** originals are re-encoded without EXIF metadata,
  stored in a private R2 bucket, and served through short-lived signed URLs.

## Architecture

![Petal system architecture: clients, API replicas, PostgreSQL, private image storage, workers, and ML inference](diagrams/system-design.svg)

The [backend guide](backend/README.md) explains the authentication, image,
classification, and deletion lifecycles. Setup and implementation details are
also available for the [Android app](android/README.md),
[PHP client](php_test_client/README.md), [ML API](ml_api/README.md), and
[toxicity catalog](toxicity/README.md).

## Run it locally

Install Docker with Compose v2.24.4 or newer, the OpenSSL command-line tool,
and [uv](https://docs.astral.sh/uv/getting-started/installation/) for the model
download. From the repository root, run:

```bash
bash run-local.sh
```

The script downloads the pinned SigLIP2 model from Hugging Face when needed and
starts the browser client, Mailpit, the backend, and private local object
storage. It creates `backend/.env.local-demo` with local credentials. The model
download is public, and the full local demo needs no Cloudflare credentials.

1. Open `http://127.0.0.1:8090/` and request a sign-in code using a test address.
2. Read the code in Mailpit at `http://127.0.0.1:8025/` and sign in.
3. Upload a plant photo. Wait for the thumbnail and classification, then try
   deleting the photo from the collection.

The API health check is at `http://127.0.0.1:8080/health`. If a port is already
in use, set `PETAL_LOCAL_API_PORT`, `PETAL_LOCAL_MAIL_PORT`, or
`PETAL_LOCAL_BROWSER_PORT` when running the script.

For the R2-backed setup, use the base Compose file with your bucket and signed
image endpoint configured. The backend guide also covers the monitoring stack.
See the [R2 setup](backend/README.md#cloudflare-r2-image-uploads) and
[monitoring guide](backend/README.md#local-monitoring).

For Android, see the [Android setup guide](android/README.md). For an emulator
using this loopback demo, run `adb reverse tcp:8080 tcp:8080` so signed
preview URLs can reach the same API. A physical phone can use the LAN setup
described in the Android guide with a LAN-accessible backend.

## Evidence and checks

| Check | Recorded result |
| --- | --- |
| Isolated backend unit and PostgreSQL integration tests | 44 passed on 2026-12-16. See the [test instructions](backend/README.md#backend-tests). |
| Fresh-export browser demo | Passed on 2026-12-16. The PHP client signed in through Mailpit, uploaded a photo, displayed the classification and signed thumbnail, and deleted the photo using local SeaweedFS storage. |
| Local storage lifecycle | Passed on 2026-12-16. Signed originals and thumbnails loaded, expired and altered preview URLs were rejected, and both objects were removed after deletion. See the [lifecycle test](backend/README.md#live-r2-lifecycle-test). |
| Live R2 lifecycle | Upload through classification, listing, deletion, and object absence passed on 2026-11-30; requires configured external services. |
| SigLIP2 demo bundle (`20261215T115750Z-df59b9cb`) | 97.28% top-1 accuracy and 97.55% macro F1 on 147 known-class test images from Ornamental Plants 23. See the [OOD benchmark notebook](ml_api/notebooks/04_OOD_Benchmark.ipynb) for the separate unknown-image evaluation workflow. |
| Android | `:app:assembleDebug --offline` passed on 2026-12-01. A walkthrough of the latest UI on a device is not recorded. |
| Local monitoring | Both API replicas scraped successfully, 13 alert rules loaded, the provisioned 16-panel Grafana dashboard was visible, and a synthetic alert reached local Mailpit on 2026-12-01. |

To reproduce the isolated backend suite:

```bash
cd backend
docker compose -f docker-compose.test.yml run --build --rm tests
docker compose -f docker-compose.test.yml down
```

## How to show the project

Sign in with a test account, upload a plant photo, and show it moving from
pending to a completed result with a linked toxicity source. Show an unknown
result and open the collection in both the Android and PHP clients.

## Limits

Identification scores are model outputs, **not calibrated probabilities** that
the plant name is correct. The unknown-image benchmark is small and cannot
establish broad out-of-distribution reliability. Toxicity findings are a lookup
for the predicted species, so a wrong identification can produce a misleading
safety result. A “listed as non-toxic” finding is not a guarantee that eating
the plant is harmless. If a cat may have eaten a plant, contact a veterinarian
or pet poison control rather than relying on this classifier.

## License

Petal's original source code and documentation are available under the
[MIT License](LICENSE).

- The downloadable ONNX bundle has its own distribution page. Google's upstream
  SigLIP2 checkpoint is published under Apache 2.0. See the [Petal model card](https://huggingface.co/vmmirchev/ornamental-plants-classifier-siglip2)
  and the [upstream SigLIP2 model card](https://huggingface.co/google/siglip2-base-patch16-224).
- Dataset images have individual licenses and attribution requirements. See
  the credits for [Ornamental Plants 23](https://huggingface.co/datasets/vmmirchev/ornamental-plants-23/blob/19841dc502bfaaf15f0310a96078b467826281a4/credits.csv)
  and [Ornamental Plants OOD](https://huggingface.co/datasets/vmmirchev/ornamental-plants-ood/blob/main/credits.csv).
- Third-party dependencies and source material retain their own terms. See the
  [toxicity catalog documentation](toxicity/README.md) for source credits.
