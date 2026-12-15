#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
run_id=20261215T115750Z-df59b9cb

(
  cd ml_api
  HF_HUB_DISABLE_IMPLICIT_TOKEN=1 uvx --from huggingface_hub hf download \
    vmmirchev/ornamental-plants-classifier-siglip2 \
    --include "releases/$run_id/*" \
    --local-dir models/pipeline
)

cd backend
ML_MODEL_BUNDLE="pipeline/releases/$run_id" \
  docker compose -p petal-portfolio up --build -d
