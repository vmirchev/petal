#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
run_id=20261215T115750Z-df59b9cb
bundle="pipeline/releases/$run_id"
bundle_dir="ml_api/models/$bundle"

for file in model.onnx model.onnx.data labels.json preprocessing.json metadata.json energy_config.json manifest.json; do
  if [[ ! -s "$bundle_dir/$file" ]]; then
    (
      cd ml_api
      HF_HUB_DISABLE_IMPLICIT_TOKEN=1 uvx --from huggingface_hub hf download \
        vmmirchev/ornamental-plants-classifier-siglip2 \
        --include "releases/$run_id/*" \
        --local-dir models/pipeline
    )
    break
  fi
done

cd backend
if [[ ! -f .env.local-demo ]]; then
  (
    umask 077
    s3_secret=$(openssl rand -hex 32) || exit 1
    signing_key=$(openssl rand -hex 32) || exit 1
    # Keep credentials stable across reruns, including simultaneous starts.
    set -o noclobber
    printf 'PETAL_LOCAL_S3_SECRET=%s\nPETAL_LOCAL_SIGNING_KEY=%s\n' \
      "$s3_secret" "$signing_key" > .env.local-demo
  ) || [[ -s .env.local-demo ]]
fi

ML_MODEL_BUNDLE="$bundle" WEB_IMAGE=petal-demo-web:local ML_API_IMAGE=petal-demo-ml:local \
  docker compose -p petal-local --env-file .env.local-demo \
    -f docker-compose.yml -f docker-compose.local.yml \
    up --build -d --wait --wait-timeout 180 \
    browser email-worker email-cleanup photo-upload-recovery thumbnail-worker \
    photo-deletion-worker classification-worker

printf '\nPetal: http://127.0.0.1:%s\nMailpit: http://127.0.0.1:%s\n' \
  "${PETAL_LOCAL_BROWSER_PORT:-8090}" "${PETAL_LOCAL_MAIL_PORT:-8025}"
