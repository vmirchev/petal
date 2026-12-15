#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
image=petal-pipeline-base:local
source "$project_dir/scripts/driver_image.sh"

ssh-add "$HOME/.ssh/id_ed25519"
ensure_pipeline_driver_image "$project_dir" "$image"

exec docker run --rm -it \
  --volume "$project_dir:/workspace" \
  --workdir /workspace \
  --mount type=volume,source=petal-huggingface-cache,target=/cache/huggingface/hub \
  --env HF_HUB_CACHE=/cache/huggingface/hub \
  --mount type=bind,src=/run/host-services/ssh-auth.sock,target=/run/host-services/ssh-auth.sock \
  --env SSH_AUTH_SOCK=/run/host-services/ssh-auth.sock \
  "$image" sh -ec '
    set -a
    . ./.env.pipeline
    set +a

    ssh-add -l
    vastai show instances --raw
    exec python pipeline.py --backend vastai --allow-paid "$@"
  ' sh "$@"
