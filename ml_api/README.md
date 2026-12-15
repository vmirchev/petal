# ML API

FastAPI inference service and training pipeline for the 23-class plant classifier.

After cloning, [download the public SigLIP2 model and start the API](#run-with-docker).
To try inference in your browser, open the [Colab notebook](notebooks/inference_colab.ipynb).

## Run the ML pipeline

Run from `ml_api/` with Python 3.11–3.13 on Linux or Apple Silicon. The pinned
training stack uses PyTorch 2.8 and ONNX Runtime 1.23.2. Use a Linux environment
on Intel Macs for the full pipeline. The Docker launcher provides a Linux driver.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[ml,tracking,storage]'
python pipeline.py --dry-run
python pipeline.py --backend local --device auto
```

Local device detection tries CUDA, MPS, then CPU. PyTorch evaluation and ONNX
export, parity, calibration, evaluation, and release run on the driver, including
when training runs on a remote GPU. The pinned direct dependencies are in
`pyproject.toml`. Record a platform-specific `pip freeze` alongside a run if you
need to reproduce its full transitive environment on the same platform.

The default SigLIP2 recipe uses the pinned dataset splits and sorted Hub folder class order,
20 epochs, batch size 32, AdamW at `3e-4` with `1e-4` weight decay, cross-entropy
with 0.1 label smoothing, and a frozen encoder with a LayerNorm, dropout, and
linear head. The best validation accuracy selects the checkpoint. Mixed
precision is opt-in for CUDA. Epoch seeds keep checkpoint recovery independent
of a prior process's data-loader state. Accelerator and library differences
can still change individual floating-point results.

### Train with DINOv3

The [DINOv3 config](configs/pipeline.dinov3.yaml) uses the frozen ViT-S/16
checkpoint, 224×224 inputs, and the same dataset splits and training defaults
as SigLIP2. Request access to the
[DINOv3 checkpoint](https://huggingface.co/facebook/dinov3-vits16-pretrain-lvd1689m)
and set `HF_TOKEN` to a read-only token authorized for the model. Start a fresh
run to train the classifier head and calibrate its OOD threshold.

```bash
./scripts/run_vastai.sh --config configs/pipeline.dinov3.yaml --no-publish
```

### Train with Pl@ntNet-300K-v2 ViT-S/16

The [Pl@ntNet config](configs/pipeline.plantnet.yaml) uses the frozen ViT-S/16
encoder from the [Pl@ntNet checkpoint](https://huggingface.co/PlantNet/plantnet-300k-v2-vits)
and trains the 23-class head on the existing splits. Evaluation and API inference
use Pl@ntNet's 224×224 bicubic resize and RGB normalization. The pipeline loads
the complete fine-tuned encoder directly from the pinned Pl@ntNet checkpoint.

```bash
./scripts/run_vastai.sh --config configs/pipeline.plantnet.yaml --no-publish
```

### Train with TinyNeXt-M

The [TinyNeXt config](configs/pipeline.tinynext.yaml) freezes the
[ImageNet-pretrained TinyNeXt-M encoder](https://huggingface.co/timm/tinynext_m.in1k)
and trains the 23-class head. It uses the checkpoint's own preprocessing and
the same ONNX parity and OOD evaluation stages as the other backbones.

```bash
python pipeline.py --config configs/pipeline.tinynext.yaml --device cpu --no-publish
```

On Intel macOS, use [the Docker launcher](scripts/run_pipeline_docker.sh) to
run the Linux driver. Choose where to train with `--backend`.

```bash
# Train on your local CPU
./scripts/run_pipeline_docker.sh --backend local --device cpu \
  --config configs/pipeline.tinynext.yaml --no-publish

# Train on Modal
./scripts/run_pipeline_docker.sh --backend modal \
  --config configs/pipeline.tinynext.yaml --no-publish
```

### Docker images

- [`Dockerfile`](Dockerfile) builds the prediction API.
- [`scripts/Dockerfile.pipeline-base`](scripts/Dockerfile.pipeline-base) builds
  `petal-pipeline-base:local`, the shared driver image used directly by the
  Vast.ai launcher.
- [`scripts/Dockerfile.modal`](scripts/Dockerfile.modal) adds the Modal client
  to the shared driver image and builds `petal-modal-driver:local`.

### OOD calibration and test images

The pipeline downloads the reviewed
[Ornamental Plants OOD dataset](https://huggingface.co/datasets/vmmirchev/ornamental-plants-ood)
to the driver's Hugging Face cache. `unknown_dev/<species>/<image>` supplies
calibration images and `unknown_test/<species>/<image>` supplies held-out OOD
evaluation images. Set `energy.ood_revision` to a commit SHA to use the same
images across new runs. A null revision resolves to the current commit at
download time and the pipeline records that SHA for resumes.

For a custom local set, leave
`energy.ood_repository` and `energy.ood_revision` null and set
`energy.calibration_dir` and `energy.test_dir`. The pipeline checks image
decoding, species separation, and duplicate image content across splits.

### Use a remote GPU

Set `storage.uri` or `PETAL_ARTIFACT_URI` to an S3-compatible prefix, such as
`s3://my-bucket/plant-pipeline`. The driver uses its AWS credential chain.
Colab workers use `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and
`AWS_SESSION_TOKEN` when applicable. Set `AWS_DEFAULT_REGION` and optionally
`AWS_ENDPOINT_URL_S3`. Use a scoped, short-lived credential that lasts through
the run and permits reads/writes and multipart uploads under the configured run
prefix. S3 needs prefix-scoped listing permission for a missing checkpoint
lookup to return a 404. Use an optional `HF_TOKEN` for private Hub inputs.
Provider and storage credentials stay out of YAML and tracking.

- **Modal.** Authenticate with `modal setup` or a Modal token configured in the
  environment. For a native driver install, include the `.[modal]` extra.
  The adapter runs an ephemeral SDK app
  with configurable GPU, CPU, memory, and timeout. The driver signs short-lived
  GET and PUT URLs for the training files and keeps the S3 signing credentials
  locally. For authenticated Hugging Face downloads, create a dedicated Modal
  Secret in the dashboard containing only a fine-grained, read-only `HF_TOKEN`.
  Set `backends.modal.secret_name` in the YAML you run to that Secret's name.
  The Pl@ntNet config references `huggingface-secret`. Leave `secret_name` null for public
  downloads. The driver uses its own Hugging Face
  credentials for any local downloads that require authentication. Optionally
  set `cache_volume` to an existing Modal Volume for Hugging Face cache reuse.
  [Modal Secrets documentation](https://modal.com/docs/guide/secrets)
- **Colab.** Install Google's official CLI with
  `uv tool install google-colab-cli==0.8.1`, then run `colab usage` interactively to
  set up and verify account authentication. For ADC, configure the
  official Colaboratory OAuth scope and set `backends.colab.auth: adc`.
  Accept Colab's terms in the browser first if the account requires it.
  GPU availability and runtime duration depend on Colab entitlements,
  compute-unit balance, and capacity. The adapter uses a named session, uploads
  source, streams worker logs, and stops its session. The
  [manual Colab notebook](notebooks/train_colab.ipynb) runs the shared pipeline
  with Drive-backed artifacts. [Official CLI](https://github.com/googlecolab/google-colab-cli)
  [Colab resource limits](https://research.google.com/colaboratory/faq.html)
- **Vast.ai.** Install the official CLI with `uv tool install vastai==1.14.0`, configure `VAST_API_KEY`, and
  register an SSH public key on the rental account. The selected offer and
  projected cost at the job timeout print before creation. Pass
  `--allow-paid` to authorize an on-demand rental inside the configured GPU,
  disk, reliability, and price limits. Use `backends.vastai.ssh_identity` for
  a specific local key, or let SSH use its configured identity. The pipeline
  saves ownership labels and instance IDs before and during provisioning, and
  verifies destruction after completion, cancellation, or failure. The driver
  signs short-lived GET and PUT URLs for the worker's training inputs,
  checkpoints, and outputs. Keep the S3 signing credentials on the driver and
  ensure they remain valid for the job. The worker receives the signed URLs and
  the optional `HF_TOKEN` for Hugging Face downloads. Use a fine-grained token
  scoped to read-only access for the dataset and model repositories the worker
  needs.
  [Official Vast.ai CLI](https://github.com/vast-ai/vast-cli)

```bash
./scripts/run_pipeline_docker.sh --backend modal --config configs/pipeline.plantnet.yaml --no-publish
python pipeline.py --backend colab --gpu T4
python pipeline.py --backend vastai --gpu RTX_4090 --allow-paid
```

The Docker launcher reuses the Vast.ai driver image and caches a second image
with the Modal SDK. It loads the local driver's variables from `.env.pipeline`
and shares the local Hugging Face cache with the Vast.ai launcher. Create your
local `.env.pipeline` from the [environment template](.env.pipeline.example)
and fill in the values for your setup. For Modal training, the launcher can use
the profile created by `modal setup`. Add `--dry-run` to preview a run.

Use Ctrl-C to cancel. After an interrupted local process, use
`python pipeline.py --cleanup-run RUN_ID` to reconcile the saved resource
records in `artifacts/RUN_ID/resources/`. For a Vast.ai allocation whose create
request lost its response, check the exact saved label in the account. Instance
IDs from other jobs and account-wide cleanup are outside this command's scope.
Set S3 lifecycle rules for incomplete multipart uploads and old attempt
prefixes based on your retention needs.

### Run individual stages or resume

```bash
python pipeline.py --resume RUN_ID
python pipeline.py --resume RUN_ID --from-stage export
python pipeline.py --resume RUN_ID --stage calibrate
python pipeline.py --resume RUN_ID --backend modal --gpu L4
```

With a downstream stage and no run specified, the CLI selects the most recently
updated run. Prefer an explicit ID when several runs share an artifact root.
A single stage verifies completed predecessors and runs only the named stage.
An explicit restart invalidates its downstream stage records. A plain resume
starts at the first missing, failed, or corrupted stage. Keep the local run
directory and original source when resuming. Switching GPU backends or changing
the local device is supported. A change to data, model, training, or acceptance
settings requires a new run.

Training saves the latest optimizer, best weights, and epoch history to
`training/checkpoint.pt` after each completed epoch. Remote training writes it
to S3 before advancing. A successful remote worker also commits its final
outputs and checksums in S3, allowing recovery after a failed download to the
driver. Frozen runs save the classification head and reconstruct the encoder
from the recorded Hugging Face commit.

MLflow defaults to a local SQLite tracking store under the artifact root. Set
`MLFLOW_TRACKING_URI` to use another tracking server, or set `DAGSHUB_TOKEN` to
send the run to the existing DagsHub experiment. MLflow authentication can
also use `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD`.
New MLflow runs use
`model_dataset-version_backend_15ep_bs32_s42_RUN-ID` as their display name.
One pipeline ID links all stages and tracking records. Use `--no-tracking`
when running without MLflow.

### Interpret evaluation and promote a bundle

`artifacts/RUN_ID` contains the resolved config, PyTorch metrics, ONNX graph and
external weights, parity and energy reports, final metrics and plots, and
checksummed stage state. ONNX exports fixed-shape single-image inputs and raw
class logits. Parity compares all held-out ID images against PyTorch, including
label order, production preprocessing, and predicted-class agreement.

Calibration uses ONNX logits from ID validation and `unknown_dev` only.
`target_id_tpr` selects the lowest observed known-energy cutoff that attains the
target acceptance. The alternative `balanced_accuracy` uses both calibration
sets. Final metrics use held-out ID test and `unknown_test`. Standard energy is
higher for OOD inputs, which are rejected above the cutoff. OOD is the positive
class for AUROC, average precision (AUPR), and FPR95. FPR95 is the fraction of ID
examples flagged at an operating point that detects at least 95% of OOD
examples. `quality_gates.max_ood_fpr` limits FPR95. The metrics also report
known-class acceptance and unknown-class rejection at the saved cutoff.
The inference API reports the negated score and cutoff for compatibility with
existing backend consumers that expect lower scores to indicate unknown.

A passing candidate is published under `models/pipeline/releases/RUN_ID`.
If S3 is configured, the release files are also uploaded and the manifest is
written last. The manifest binds artifact checksums to the data, model, code,
and runtime provenance. To enable deployment, configure all four acceptance
thresholds and require parity **before** creating the run. Optionally set
`quality_gates.compare_current` to require the candidate to match or exceed
the selected pipeline release on the same held-out inputs.

```bash
python pipeline.py --config configs/pipeline.siglip2.yaml --deploy
python pipeline.py --resume RUN_ID --stage deploy --deploy
python pipeline.py --rollback
```

Deployment selects the verified release by atomically updating
`models/pipeline/deployment.json`, with the prior pipeline release recorded for
rollback. Set `deployment.compose_file: docker-compose.yml` to recreate the
existing `ml-api` service automatically and wait for its health endpoint to
report the selected run. The same setting works with
`../backend/docker-compose.yml` in the full stack. A failed rollout restores
the prior selection and attempts to restore the prior service. Use the same
config with `--rollback` to apply rollback to the running service.

With `compose_file` unset, deployment updates the release selection. Set
`MODEL_DIR` to the registry on a directly launched service, or use
`ML_MODEL_BUNDLE=pipeline docker compose up -d --no-deps --force-recreate ml-api`
when applying the selection to an existing Compose service. Check
`GET /health` for the expected run ID.

### Test locally

```bash
python -m unittest discover -s tests
```

The default suite includes mocked provider lifecycle checks and a tiny CPU run
that exercises training, ONNX, calibration, release, and deployment selection.
Live cloud tests are opt-in. Point `PETAL_TEST_CLOUD_RUN` at a separately
initialized run with the external artifact store configured, set
`PETAL_TEST_CLOUD_BACKEND` to the provider, and run
`python -m unittest discover -s tests -p test_pipeline_cloud.py`.
Vast.ai additionally requires `PETAL_TEST_ALLOW_PAID=yes`.
Use a separate run for each provider so a completed attempt is not reused.

## Training dataset

The pipeline uses the pinned
[Ornamental Plants 23 release](https://huggingface.co/datasets/vmmirchev/ornamental-plants-23/tree/19841dc502bfaaf15f0310a96078b467826281a4).
It provides 1,168 train, 146 validation, and 147 test images across 23 classes.
The loader downloads the pinned JPEGs into the Hugging Face Hub cache and
checks the split counts, labels, and image fingerprints before training.

The [training notebook](notebooks/01_Train_Plant_Fetcher_Export.ipynb),
[run comparison notebook](notebooks/02_Compare_Training_Runs.ipynb), and
[OOD benchmark notebook](notebooks/04_OOD_Benchmark.ipynb) are research
notebooks. They use Google Drive for their own run artifacts and inputs.

## Prepare a model bundle

Use `pipeline.py` to train, export, validate, and calibrate a bundle. With
`--no-publish`, the complete candidate is written to
`artifacts/RUN_ID/release/`. A published run is installed in
`models/pipeline/releases/RUN_ID/`. To serve a candidate or downloaded bundle,
put the complete release in that directory:

```text
models/pipeline/releases/RUN_ID/
  model.onnx
  model.onnx.data     # if included in the release
  labels.json
  preprocessing.json
  metadata.json
  energy_config.json
  manifest.json
```

Keep the files listed in `manifest.json` together. The API uses the bundle's
calibrated energy cutoff to return `recognition_status=unknown` when it declines
an identification.

## Run with Docker

### Download the demo bundle

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). From
`ml_api/`, download the public
[SigLIP2 release](https://huggingface.co/vmmirchev/ornamental-plants-classifier-siglip2/tree/main/releases/20261215T115750Z-df59b9cb):

```bash
run_id=20261215T115750Z-df59b9cb

HF_HUB_DISABLE_IMPLICIT_TOKEN=1 uvx --from huggingface_hub hf download \
  vmmirchev/ornamental-plants-classifier-siglip2 \
  --include "releases/$run_id/*" \
  --local-dir models/pipeline
```

The download needs no Hugging Face account or training credentials. For the
full backend stack, return to the [project quickstart](../README.md#run-it-locally).

### Start the standalone ML API

With Docker running, start the standalone API from `ml_api/`:

```bash
ML_MODEL_BUNDLE=pipeline/releases/20261215T115750Z-df59b9cb docker compose up --build
```

Open `http://127.0.0.1:18000/health` and check `model.source_run_name` to confirm
which bundle the API loaded. Docker is also the recommended option on Intel Macs.

To start the service with a bundle you already have under
`models/pipeline/releases/`, use its run ID:

```bash
ML_MODEL_BUNDLE=pipeline/releases/RUN_ID docker compose up --build
```

The API is available at `http://127.0.0.1:18000/docs` by default. Set
`ML_API_HOST_PORT` to choose another host port. Docker runs the service on
Linux with Python 3.13 and mounts `models/` read-only, so your ONNX model
is not copied into the image or committed to Git.

Stop it with `Ctrl+C`; use `docker compose down` to remove the stopped container.

## Run directly on the host

```bash
cd ml_api
# Intel Macs require Python 3.11 for the available ONNX Runtime wheel.
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
MODEL_DIR="$PWD/models/pipeline/releases/RUN_ID" .venv/bin/uvicorn app.main:app --reload
```

On Apple Silicon or Linux, use a supported current Python (3.11+): replace
`python3.11` above with the desired interpreter. Production should run on Linux,
where current ONNX Runtime x86-64 wheels are available.

Open `http://127.0.0.1:18000/docs` for the interactive API docs.

Example prediction:

```bash
curl -X POST http://127.0.0.1:18000/predict \
  -F 'image=@/absolute/path/to/flower.jpg'
```

The response returns the selected model architecture/run, server-side preprocessing-plus-inference time in milliseconds, and the three most likely labels with softmax confidence values. The service loads the ONNX Runtime session once at startup and uses the exported `preprocessing.json`; do not substitute training augmentations at inference time.
