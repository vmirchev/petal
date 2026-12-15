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

Install Docker with Compose. The demo uses a public SigLIP2 model bundle and
Mailpit for local sign-in. To try photo uploads, previews, and classification,
you also need a private R2 test bucket and a CDN or edge worker that validates
signed image URLs.

After configuring `backend/.env` as described in step 2, you can download the
bundle and start Compose in one command with `bash run-local.sh` from the
repository root. The script uses `uvx` from [uv](https://docs.astral.sh/uv/getting-started/installation/)
and starts the `petal-portfolio` Compose project.

1. Follow the [Hugging Face download instructions](ml_api/README.md#download-the-demo-bundle)
   to put the bundle in `ml_api/models/pipeline/releases/20261215T115750Z-df59b9cb/`.
   The backend stack in step 3 starts the ML service.
2. From the repository root, copy the local backend configuration:

   ```bash
   cp backend/.env.example backend/.env
   ```

   For the full photo workflow, set the R2 and CDN values in `backend/.env`
   using the [backend storage guide](backend/README.md#cloudflare-r2-image-uploads).

3. From the repository root, start the API, database, workers, Mailpit, and
   private ML service with the downloaded bundle:

   ```bash
   cd backend
   ML_MODEL_BUNDLE=pipeline/releases/20261215T115750Z-df59b9cb docker compose up --build
   ```

   The API health check is at `http://localhost:8080/health`; development
   sign-in codes arrive in Mailpit at `http://localhost:8025`. The provisioned
   monitoring dashboard is at `http://127.0.0.1:3000`; see the
   [backend monitoring guide](backend/README.md#local-monitoring).

4. In another terminal, start the PHP client from the repository root:

   ```bash
   php -d upload_max_filesize=10M -d post_max_size=12M -S 127.0.0.1:8090 -t php_test_client
   ```

   Open `http://127.0.0.1:8090/` and sign in with a code from Mailpit.

5. For Android, set the API address in
   [`android/app/src/debug/.../ApiConfig.kt`](android/app/src/debug/java/com/petalsafe/app/data/ApiConfig.kt)
   to your computer's LAN address, then build the debug APK:

   ```bash
   cd android
   ./gradlew :app:assembleDebug
   ```

   Install `android/app/build/outputs/apk/debug/app-debug.apk`. The
   [Android setup guide](android/README.md) covers a physical phone, emulator,
   and the local-network prompt.

This HTTP setup is for local development. HTTPS, production secrets, and public
hosting are future deployment work, not requirements for sharing the code on
GitHub.

## Evidence and checks

| Check | Recorded result |
| --- | --- |
| Isolated backend unit and PostgreSQL integration tests | 38 passed on 2026-12-01; see [test instructions](backend/README.md#backend-tests). |
| Live R2 lifecycle | Upload through classification, listing, deletion, and object absence passed on 2026-11-30; requires configured external services. |
| SigLIP2 demo bundle (`20261215T115750Z-df59b9cb`) | 97.28% top-1 accuracy and 97.55% macro F1 on 147 known-class test images from Ornamental Plants 23. See the [OOD benchmark notebook](ml_api/notebooks/04_OOD_Benchmark.ipynb) for the separate unknown-image evaluation workflow. |
| Android | `:app:assembleDebug --offline` passed on 2026-12-01. A walkthrough of the latest UI on a device is not recorded. |
| PHP client | PHP lint, JavaScript syntax, and representative template rendering passed on 2026-12-01. A phone/desktop visual walkthrough of the latest styling is not recorded. |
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
