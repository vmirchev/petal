"""Production quality checks, immutable bundles, and atomic deployment selection."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from .artifacts import ObjectStore, digest, exclusive, inventory, read_json, write_json

MODELS_ROOT = Path(__file__).resolve().parents[1] / "models"
RELEASE_INPUTS = {"labels.json": "export/labels.json", "preprocessing.json": "export/preprocessing.json",
                  "energy_config.json": "calibration/energy_config.json"}
CRITERIA = {"min_accuracy": "accuracy", "min_macro_f1": "macro_f1",
            "min_ood_auroc": "ood_auroc", "max_ood_fpr": "ood_fpr95"}


def metric_checks(config, metrics, current=None):
    checks = {}
    for criterion, key in CRITERIA.items():
        value = metrics.get(key)
        limit = config.thresholds[criterion]
        minimize = criterion.startswith("max_")
        valid = isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 1
        passed = valid and (limit is None or (value <= limit if minimize else value >= limit))
        checks[key] = {"value": value, "limit": limit, "passed": passed}
        if current is not None:
            baseline = current[key]
            checks[key]["current"] = baseline
            checks[key]["passed"] = passed and (value <= baseline if minimize else value >= baseline)
    return checks


def bundle_sources(root):
    names = read_json(root / "export/model_files.json")
    if "model.onnx" not in names or any(Path(name).name != name or not name.startswith("model.onnx") for name in names):
        raise ValueError("Invalid ONNX file inventory")
    return {**RELEASE_INPUTS, **{name: f"export/{name}" for name in names}}


def provenance(config, root):
    state = read_json(root / "pipeline_state.json")
    training = read_json(root / "training/metrics.json")
    return {
        "source_run_name": root.name, "dataset_id": config.dataset.repository,
        "dataset_version": config.dataset.version, "dataset_revision": config.dataset.revision,
        "ood_repository": config.energy.ood_repository, "ood_revision": config.energy.ood_revision,
        "model_architecture": config.model.architecture, "pretrained_weights": config.model.pretrained_id,
        "pretrained_revision": config.model.revision, "git_commit": state["git_commit"],
        "source_sha256": state["source_sha256"], "recipe_sha256": state["static_config_sha256"],
        "validated_data_sha256": digest(root / "data/validated.json"), "seed": config.project.seed,
        "backend": training["backend"], "execution": training["executions"],
        "onnx": read_json(root / "export/parity.json"),
        "evaluation_inputs_sha256": evaluation_inputs(root),
    }


def evaluation_inputs(root):
    data = read_json(root / "data/validated.json")
    return sha256(json.dumps([data["classes"], data["known"]["test"], data["ood"]["test"]],
                             sort_keys=True).encode()).hexdigest()


def verify_bundle(bundle):
    manifest = read_json(bundle / "manifest.json")
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported release manifest version")
    files = manifest["files"]
    required = {"model.onnx", "labels.json", "preprocessing.json", "energy_config.json", "metadata.json"}
    if not required <= files.keys() or any(Path(name).name != name for name in files):
        raise ValueError("Release manifest is incomplete or contains unsafe paths")
    if any(path.is_symlink() or not path.is_file() for path in bundle.iterdir()):
        raise ValueError("Release contains unexpected filesystem entries")
    if {name: checksum for name, checksum in inventory(bundle).items() if name != "manifest.json"} != files:
        raise ValueError("Release checksum verification failed")
    metadata = read_json(bundle / "metadata.json")
    if manifest["provenance"] != metadata or metadata["source_run_name"] != manifest["run_id"]:
        raise ValueError("Release provenance disagrees with metadata")
    return manifest


def production_check(bundle):
    import numpy as np
    import onnx
    from PIL import Image

    from app.inference import OnnxFlowerClassifier

    model_path = bundle / "model.onnx"
    model = onnx.load(model_path, load_external_data=False)
    for tensor in model.graph.initializer:
        if tensor.data_location == onnx.TensorProto.EXTERNAL:
            location = next((part.value for part in tensor.external_data if part.key == "location"), "")
            if not location or Path(location).name != location or not location.startswith("model.onnx."):
                raise ValueError("ONNX external data must live beside the packaged model")
            if not (bundle / location).is_file():
                raise ValueError(f"Missing ONNX external data {location}")
    onnx.checker.check_model(str(model_path))
    classifier = OnnxFlowerClassifier(bundle)
    with Image.new("RGB", (269, 251), (25, 50, 75)) as image:
        pixels = classifier.preprocess(image)
        outputs = classifier.session.run([classifier.output_name], {classifier.input_name: pixels})[0]
        if outputs.shape != (1, len(classifier.classes)) or not np.isfinite(outputs).all():
            raise ValueError("Production inference returned invalid logits")
        decision = classifier.classify(image)
        if (decision.energy_score < decision.energy_threshold) != (decision.recognition_status == "unknown"):
            raise ValueError("Production energy response disagrees with recognition status")


def populate(config, root, bundle, *, links=False):
    for name, relative in bundle_sources(root).items():
        source = root / relative
        if not source.is_file() or source.stat().st_size == 0:
            raise ValueError(f"Missing or empty release artifact {relative}")
        if links:
            os.link(source, bundle / name)
        else:
            shutil.copyfile(source, bundle / name)
    metadata = provenance(config, root)
    metadata["metrics"] = read_json(root / "evaluation/metrics.json")
    write_json(bundle / "metadata.json", metadata)
    return metadata


def current_baseline(config, root):
    registry = Path(config.storage.release_root)
    pointer = registry / "deployment.json"
    if not pointer.is_file():
        return None
    bundle = deployed_bundle(registry, read_json(pointer)["current"])
    baseline = verify_bundle(bundle)["provenance"]
    if baseline["evaluation_inputs_sha256"] != evaluation_inputs(root):
        raise ValueError("Current release was evaluated on different test inputs")
    return baseline["metrics"]


def quality_gate(config, root):
    metrics = read_json(root / "evaluation/metrics.json")
    parity = read_json(root / "export/parity.json")
    checks = metric_checks(config, metrics)
    checks["onnx_parity"] = {"passed": parity["passed"] or not config.quality_gates.require_onnx_parity,
                             "required": config.quality_gates.require_onnx_parity}
    try:
        if config.quality_gates.compare_current:
            checks.update(metric_checks(config, metrics, current_baseline(config, root)))
    except Exception as error:
        checks["current_release"] = {"passed": False, "error": str(error)}
    try:
        with tempfile.TemporaryDirectory(dir=root) as work:
            bundle = Path(work)
            populate(config, root, bundle, links=True)
            production_check(bundle)
        checks["production_compatibility"] = {"passed": True}
    except Exception as error:
        checks["production_compatibility"] = {"passed": False, "error": str(error)}
    passed = all(check["passed"] for check in checks.values())
    write_json(root / "evaluation/quality_gates.json", {"passed": passed, "checks": checks})
    if not passed:
        raise ValueError("Quality gate failed: " + ", ".join(key for key, check in checks.items() if not check["passed"]))


def package(config, root):
    if not read_json(root / "evaluation/quality_gates.json")["passed"]:
        raise ValueError("A passing quality gate is required")
    with tempfile.TemporaryDirectory(dir=root) as work:
        bundle = Path(work) / "release"
        bundle.mkdir()
        metadata = populate(config, root, bundle)
        write_json(bundle / "manifest.json", {"schema_version": 1, "run_id": root.name,
                                               "files": inventory(bundle), "provenance": metadata})
        verify_bundle(bundle)
        production_check(bundle)
        move_immutable(bundle, root / "release")


def move_immutable(source, destination):
    if destination.exists():
        if verify_bundle(source) != verify_bundle(destination):
            raise ValueError(f"Immutable release already exists with different contents: {destination}")
    else:
        source.replace(destination)


def publish(config, root):
    bundle = root / "release"
    manifest = verify_bundle(bundle)
    if manifest["run_id"] != root.name:
        raise ValueError("Release belongs to another run")
    registry = Path(config.storage.release_root)
    versions = registry / "releases"
    versions.mkdir(parents=True, exist_ok=True)
    with exclusive(registry / ".deployment.lock"):
        target = versions / root.name
        if target.exists():
            if verify_bundle(target) != manifest:
                raise ValueError(f"Immutable release already exists with different contents: {target}")
        else:
            with tempfile.TemporaryDirectory(dir=versions) as work:
                staged = Path(work) / "bundle"
                shutil.copytree(bundle, staged)
                move_immutable(staged, target)
    if config.storage.uri:
        store = ObjectStore(config.storage.uri, root.name)
        for name in manifest["files"]:
            store.put(bundle / name, f"release/{name}")
        store.put(bundle / "manifest.json", "release/manifest.json")
    write_json(root / "release_published.json", {"run_id": root.name, "manifest_sha256": digest(bundle / "manifest.json")})


def deployed_bundle(registry, run_id):
    from app.settings import valid_release_id

    if not valid_release_id(run_id):
        raise ValueError("Invalid release identifier")
    return registry / "releases" / run_id


def compose_rollout(config, selector, expected_run, *, build=False):
    """Start the existing ML API service and check the run it actually loaded."""
    compose_file = str(config.deployment.compose_file)
    command = ["docker", "compose", "-f", compose_file]
    environment = dict(os.environ)
    if selector is not None:
        environment["ML_MODEL_BUNDLE"] = selector
    deadline = time.monotonic() + config.deployment.rollout_timeout_seconds
    subprocess.run([*command, "up", "-d", "--no-deps", "--force-recreate",
                    *(["--build"] if build else []), "ml-api"],
                   env=environment, timeout=config.deployment.rollout_timeout_seconds, check=True)
    health_script = ("from urllib.request import urlopen; "
                     "print(urlopen('http://127.0.0.1:8000/health', timeout=2).read().decode())")
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            result = subprocess.run([*command, "exec", "-T", "ml-api", "python", "-c", health_script],
                                    env=environment, timeout=min(remaining, 6), check=True,
                                    capture_output=True, text=True)
            health = json.loads(result.stdout)
            active_run = health["model"]["source_run_name"]
            if health["status"] == "ok" and (expected_run is None or active_run == expected_run):
                return
        except (subprocess.SubprocessError, ValueError, KeyError):
            pass
        time.sleep(max(0, min(2, deadline - time.monotonic())))
    raise TimeoutError(f"Docker Compose ml-api did not report the expected model run {expected_run}")


def activate(config, pointer, previous, next_state):
    selector = None
    if config.deployment.compose_file:
        compose_file = Path(config.deployment.compose_file)
        if not compose_file.is_file() or not shutil.which("docker"):
            raise ValueError("Docker and the configured deployment.compose_file are required for live rollout")
        try:
            selector = pointer.parent.resolve().relative_to(MODELS_ROOT.resolve()).as_posix()
        except ValueError as error:
            raise ValueError("The Compose release registry must be inside ml_api/models") from error
    write_json(pointer, next_state)
    if selector is None:
        return
    try:
        compose_rollout(config, selector, next_state["current"], build=True)
    except BaseException as error:
        if previous:
            write_json(pointer, previous)
        else:
            pointer.unlink(missing_ok=True)
        try:
            compose_rollout(config, selector if previous else None, previous.get("current"))
        except Exception as restore_error:
            raise RuntimeError(f"Compose rollout failed and the prior model pointer was restored, "
                               f"but the prior service could not be verified: {restore_error}") from error
        raise


def deploy(config, root):
    config.validate()
    if not config.deployment.enabled or not read_json(root / "evaluation/quality_gates.json")["passed"]:
        raise ValueError("Deployment requires explicit enablement and a passing quality gate")
    registry = Path(config.storage.release_root)
    bundle = deployed_bundle(registry, root.name)
    publication = read_json(root / "release_published.json")
    pointer_file = registry / "deployment.json"
    with exclusive(registry / ".deployment.lock"):
        manifest = verify_bundle(bundle)
        if manifest["run_id"] != root.name or publication["manifest_sha256"] != digest(bundle / "manifest.json"):
            raise ValueError("The published release differs from the gated candidate")
        checks = metric_checks(config, manifest["provenance"]["metrics"])
        if not all(check["passed"] for check in checks.values()) or not read_json(root / "export/parity.json")["passed"]:
            raise ValueError("The published candidate failed deployment thresholds")
        production_check(bundle)
        state = read_json(pointer_file) if pointer_file.is_file() else {}
        if state.get("current") != root.name:
            if config.quality_gates.compare_current:
                checks = metric_checks(config, manifest["provenance"]["metrics"], current_baseline(config, root))
                if not all(check["passed"] for check in checks.values()):
                    raise ValueError("Candidate failed comparison with the current deployment")
        next_state = state if state.get("current") == root.name else {"current": root.name, "previous": state.get("current")}
        activate(config, pointer_file, state, next_state)
    write_json(root / "deployment.json", {"active_release": root.name})


def rollback(config):
    registry = Path(config.storage.release_root)
    pointer = registry / "deployment.json"
    with exclusive(registry / ".deployment.lock"):
        state = read_json(pointer)
        previous = state.get("previous")
        if not previous:
            raise ValueError("There is no previous pipeline release to roll back to")
        bundle = deployed_bundle(registry, previous)
        if verify_bundle(bundle)["run_id"] != previous:
            raise ValueError("Previous release identifier disagrees with its manifest")
        production_check(bundle)
        activate(config, pointer, state, {"current": previous, "previous": state["current"]})
    return previous
