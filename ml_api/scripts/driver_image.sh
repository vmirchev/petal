# Build the shared Linux driver when its inputs change.
pipeline_driver_inputs_match() {
  local project_dir=$1 image=$2 cached_inputs=$3 dockerfile_sha
  dockerfile_sha=$(shasum -a 256 "$project_dir/scripts/Dockerfile.pipeline-base" | cut -d ' ' -f 1)
  docker run --rm -i --entrypoint python "$image" -c '
import hashlib
from pathlib import Path
import sys
import tomllib

cached_label, dockerfile_sha = sys.argv[1:]
previous = Path("/opt/petal/pyproject.toml").read_bytes()
previous_sha = hashlib.sha256(previous).hexdigest()
inputs = f"{previous_sha}  pyproject.toml\n{dockerfile_sha}  scripts/Dockerfile.pipeline-base\n"
if hashlib.sha256(inputs.encode()).hexdigest() != cached_label:
    sys.exit(1)

current_project = tomllib.load(sys.stdin.buffer)["project"]
previous_project = tomllib.loads(previous.decode())["project"]
extras = ("ml", "tracking", "storage")
sys.exit(not (
    current_project["dependencies"] == previous_project["dependencies"]
    and all(current_project["optional-dependencies"][extra] == previous_project["optional-dependencies"][extra]
            for extra in extras)
))
' "$cached_inputs" "$dockerfile_sha" < "$project_dir/pyproject.toml"
}

ensure_pipeline_driver_image() {
  local project_dir=$1 image=$2 image_inputs cached_inputs
  image_inputs=$(
    cd "$project_dir"
    shasum -a 256 pyproject.toml scripts/Dockerfile.pipeline-base | shasum -a 256 | cut -d ' ' -f 1
  )

  cached_inputs=$(docker image inspect --format '{{ index .Config.Labels "org.petal.driver.build-inputs" }}' "$image" 2>/dev/null) || cached_inputs=
  if [[ "$cached_inputs" == "$image_inputs" ]]; then
    return
  fi
  if [[ -n "$cached_inputs" ]] && pipeline_driver_inputs_match "$project_dir" "$image" "$cached_inputs"; then
    return
  fi
  tar -C "$project_dir" -cf - pyproject.toml scripts/Dockerfile.pipeline-base |
    docker build --file scripts/Dockerfile.pipeline-base \
      --label "org.petal.driver.build-inputs=$image_inputs" --tag "$image" -
}
