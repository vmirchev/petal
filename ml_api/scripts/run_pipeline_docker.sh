#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
base_image=petal-pipeline-base:local
image=petal-modal-driver:local
source "$project_dir/scripts/driver_image.sh"

ensure_pipeline_driver_image "$project_dir" "$base_image"
base_id=$(docker image inspect --format '{{.Id}}' "$base_image")
image_inputs=$(
  cd "$project_dir"
  { printf '%s\n' "$base_id"; shasum -a 256 pyproject.toml scripts/Dockerfile.modal; } | shasum -a 256 | cut -d ' ' -f 1
)
cached_inputs=$(docker image inspect --format '{{ index .Config.Labels "org.petal.driver.build-inputs" }}' "$image" 2>/dev/null) || cached_inputs=
if [[ "$cached_inputs" != "$image_inputs" ]]; then
  tar -C "$project_dir" -cf - pyproject.toml scripts/Dockerfile.modal |
    docker build --file scripts/Dockerfile.modal \
      --label "org.petal.driver.build-inputs=$image_inputs" --tag "$image" -
fi

docker_args=(--rm -i)
if [[ -t 0 && -t 1 ]]; then
  docker_args+=(-t)
fi
modal_config=${MODAL_CONFIG_PATH:-$HOME/.modal.toml}
if [[ -f "$modal_config" ]]; then
  docker_args+=(--volume "$modal_config:/root/.modal.toml:ro")
fi

exec docker run "${docker_args[@]}" \
  --shm-size=512m \
  --volume "$project_dir:/workspace" \
  --workdir /workspace \
  --mount type=volume,source=petal-huggingface-cache,target=/cache/huggingface/hub \
  --env HF_HUB_CACHE=/cache/huggingface/hub \
  --env MODAL_PROFILE --env MODAL_ENVIRONMENT \
  --env MODAL_TOKEN_ID --env MODAL_TOKEN_SECRET \
  "$image" sh -ec '
    set -a
    . ./.env.pipeline
    set +a
    exec python pipeline.py --backend modal "$@"
  ' sh "$@"
