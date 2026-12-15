"""Sequential pipeline driver with verified stage dependencies and resumable state."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import subprocess
from uuid import uuid4

from .artifacts import ObjectStore, digest, exclusive, read_json, write_json, write_text
from .backends import backend_for
from .backends.base import Job, source_paths, SOURCE
from .config import config_yaml, static_config
from .data import acquire, ood_directories, resolve_revisions, validate_sets
from .tracking import Tracker
from .training.train import CHECKPOINT, TRAIN_INPUTS, TRAIN_OUTPUTS, log, save_torch


@dataclass(frozen=True)
class Stage:
    name: str
    outputs: tuple[str, ...]


STAGES = (
    Stage("download", ("data/download.json",)),
    Stage("validate", ("data/validated.json",)),
    Stage("initialize", ("training/initial.pt", "export/preprocessing.json", "export/labels.json")),
    Stage("train", TRAIN_OUTPUTS),
    Stage("evaluate_pytorch", ("evaluation/pytorch_metrics.json", "evaluation/pytorch_test.npz")),
    Stage("export", ("export/model_files.json",)),
    Stage("parity", ("export/parity.json", "evaluation/onnx_test.npz")),
    Stage("calibrate", ("calibration/energy_config.json",)),
    Stage("evaluate", ("evaluation/metrics.json", "evaluation/confusion_matrix.png",
                       "evaluation/energy_distribution.png", "evaluation/energy_distributions.npz")),
    Stage("gate", ("evaluation/quality_gates.json",)),
    Stage("package", ("release/manifest.json",)),
    Stage("publish", ("release_published.json",)),
    Stage("deploy", ("deployment.json",)),
)
STAGE_NAMES = tuple(stage.name for stage in STAGES)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def source_digest():
    value = sha256()
    for path in source_paths():
        value.update(str(path.relative_to(SOURCE)).encode())
        value.update(path.read_bytes())
    # The driver is outside the Python package.
    value.update((SOURCE / "pipeline.py").read_bytes())
    return value.hexdigest()


def git_commit():
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=SOURCE, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return result.stdout.strip() if not result.returncode else None


def select_stages(config, only=None, start=None):
    if (only == "deploy" or start == "deploy") and not config.deployment.enabled:
        raise ValueError("Deployment requires --deploy or deployment.enabled: true")
    if only:
        return [STAGES[STAGE_NAMES.index(only)]]
    begin = STAGE_NAMES.index(start) if start else 0
    return [stage for stage in STAGES[begin:] if stage.name != "deploy" or config.deployment.enabled]


def outputs_for(stage, root):
    files = list(stage.outputs)
    if stage.name == "export":
        from .release import bundle_sources

        files.extend(path for path in bundle_sources(root).values() if path.startswith("export/model.onnx"))
    if stage.name == "package":
        files.extend(f"release/{name}" for name in read_json(root / "release/manifest.json")["files"])
    return files


def valid_result(stage, root, state):
    entry = state["stages"].get(stage.name, {})
    if entry.get("status") not in {"completed", "produced"}:
        return False
    try:
        paths = outputs_for(stage, root)
        return bool(paths) and {path: digest(root / path) for path in paths} == entry["files"]
    except (OSError, ValueError, KeyError):
        return False


def initialize(config, root):
    from .training.model import build_model, preprocessing, seed_everything

    data = read_json(root / "data/validated.json")
    labels = data["classes"]
    seed_everything(config.project.seed)
    model = build_model(config)
    save_torch(root / "training/initial.pt", {"weights": model.saved_module.state_dict(), "labels": labels})
    write_json(root / "export/preprocessing.json", preprocessing(config, encoder=model.encoder))
    write_json(root / "export/labels.json", {"index_to_class": labels,
                                            "class_to_idx": {name: index for index, name in enumerate(labels)},
                                            "export_class_to_idx": data["export_class_to_idx"]})


def clean_resources(config, root):
    for path in sorted((root / "resources").glob("*.json")):
        data = read_json(path)
        if data["status"] != "released":
            backend_for(config, name=data["backend"]).cleanup(path)


class Workflow:
    def __init__(self, config, root, *, allow_paid=False):
        self.config = config
        self.root = root
        self.allow_paid = allow_paid
        self.state_file = root / "pipeline_state.json"
        self.resolved_file = root / "config.resolved.yaml"

    def save(self):
        write_json(self.state_file, self.state)

    def download(self):
        resolve_revisions(self.config)
        write_text(self.resolved_file, config_yaml(self.config))
        acquire(self.config)
        ood_directories(self.config)
        write_json(self.root / "data/download.json", {
            "repository": self.config.dataset.repository, "revision": self.config.dataset.revision,
            "model_revision": self.config.model.revision, "splits": self.config.dataset.splits,
            "ood_repository": self.config.energy.ood_repository, "ood_revision": self.config.energy.ood_revision,
        })

    def recover_training(self, store, attempt, *, required=False):
        root = self.root
        marker = root / "training/remote_complete.json"
        if not store.get(marker, f"attempts/{attempt}/complete.json", optional=not required):
            return False
        expected = read_json(marker)
        if set(expected) != set(TRAIN_OUTPUTS):
            raise ValueError("Invalid remote training artifact manifest")
        for path in TRAIN_OUTPUTS:
            store.get(root / path, f"attempts/{attempt}/outputs/{path}")
            if digest(root / path) != expected[path]:
                raise ValueError(f"Remote training artifact checksum failed for {path}")
        if self.config.training.checkpoint_every_epoch:
            store.get(root / CHECKPOINT, CHECKPOINT)
        return True

    def training_job(self):
        config, root = self.config, self.root
        remote = config.execution.backend != "local"
        store = ObjectStore(config.storage.uri, root.name) if config.storage.uri else None
        if remote and store is None:
            raise ValueError("Remote training requires storage.uri")
        attempts_path = root / "training/remote_attempts.json"
        attempts = read_json(attempts_path) if attempts_path.is_file() else []
        if store and attempts and self.recover_training(store, attempts[-1]["id"]):
            self.state["stages"]["train"]["execution"] = attempts[-1].get("execution", {})
            return
        backend = backend_for(config, self.allow_paid)
        backend.validate()
        for index in range(config.execution.max_retries + 1):
            attempt = uuid4().hex
            job = Job(root.name, attempt, root, config.execution.timeout_minutes * 60)
            if remote:
                inputs = {}
                for path in TRAIN_INPUTS:
                    store.put(root / path, f"attempts/{attempt}/inputs/{path}")
                    inputs[path] = digest(root / path)
                manifest = root / "training/remote_inputs.json"
                write_json(manifest, inputs)
                store.put(manifest, f"attempts/{attempt}/inputs/manifest.json")
                attempts.append({"id": attempt})
                write_json(attempts_path, attempts)
            try:
                try:
                    backend.prepare(job)
                    result = backend.execute(job)
                except KeyboardInterrupt:
                    backend.cancel(job.resource_file)
                    raise
                finally:
                    backend.cleanup(job.resource_file)
            except Exception as error:
                from .backends.base import AuthorizationRequired

                if (isinstance(error, AuthorizationRequired) or index == config.execution.max_retries
                        or (job.resource_file.is_file() and read_json(job.resource_file)["status"] != "released")):
                    raise
                log("training_retry", attempt=index + 1, error=str(error))
                continue
            if remote:
                attempts[-1]["execution"] = asdict(result)
                write_json(attempts_path, attempts)
                self.recover_training(store, attempt, required=True)
            self.state["stages"]["train"]["execution"] = asdict(result)
            return

    def execute(self, stage):
        from . import release

        config, root = self.config, self.root
        if stage == "download":
            return self.download()
        if stage == "validate":
            return write_json(root / "data/validated.json", validate_sets(config, acquire(config)))
        if stage == "initialize":
            return initialize(config, root)
        if stage == "train":
            return self.training_job()
        if stage in {"gate", "package", "publish", "deploy"}:
            method = {"gate": release.quality_gate, "package": release.package,
                      "publish": release.publish, "deploy": release.deploy}[stage]
        else:
            from . import evaluation
            method = {"evaluate_pytorch": evaluation.evaluate_pytorch, "export": evaluation.export_onnx,
                      "parity": evaluation.validate_parity, "calibrate": evaluation.calibrate,
                      "evaluate": evaluation.evaluate_onnx}[stage]
        return method(config, root)

    def run(self, stages, *, replay=False):
        self.root.mkdir(parents=True, exist_ok=True)
        with exclusive(self.root / ".pipeline.lock"):
            self.run_locked(stages, replay=replay)

    def run_locked(self, stages, *, replay):
        root = self.root
        if self.state_file.is_file():
            self.state = read_json(self.state_file)
            if self.state["source_sha256"] != source_digest():
                raise ValueError("Source files differ from the original run. Restore the original code or start a new run.")
        else:
            self.state = {"schema_version": 1, "run_id": root.name, "created_at": timestamp(),
                          "git_commit": git_commit(), "source_sha256": source_digest(), "stages": {}}
        config_hash = sha256(json.dumps(static_config(self.config), sort_keys=True).encode()).hexdigest()
        if self.state.setdefault("static_config_sha256", config_hash) != config_hash:
            raise ValueError("The saved data, model, training, or quality settings changed. Start a new run.")
        download_record = self.state["stages"].get("download", {})
        if download_record.get("status") in {"produced", "completed"} and valid_result(STAGES[0], root, self.state):
            downloaded = read_json(root / "data/download.json")
            if (self.config.dataset.revision != downloaded["revision"]
                    or self.config.model.revision != downloaded["model_revision"]
                    or self.config.energy.ood_repository != downloaded.get("ood_repository")
                    or self.config.energy.ood_revision != downloaded.get("ood_revision")):
                raise ValueError("The saved immutable dataset or model revision changed")
        records = self.state["stages"]
        first = STAGE_NAMES.index(stages[0].name)
        for previous in STAGES[:first]:
            if records.get(previous.name, {}).get("status") != "completed" or not valid_result(previous, root, self.state):
                raise ValueError(f"{stages[0].name} requires a verified {previous.name} stage")
        clean_resources(self.config, root)
        write_text(self.resolved_file, config_yaml(self.config))
        self.save()
        tracker = Tracker(self.config, root, self.state, self.save)
        for stage in stages:
            name = stage.name
            entry = records.get(name, {})
            valid = valid_result(stage, root, self.state)
            if valid and not replay and entry["status"] == "completed" and name != "deploy":
                continue
            self.state.update(status="running", updated_at=timestamp())
            try:
                if replay or not valid or (name == "deploy" and entry["status"] == "completed"):
                    for downstream in STAGES[STAGE_NAMES.index(name):]:
                        records.pop(downstream.name, None)
                    records[name] = {"status": "running", "started_at": timestamp()}
                    if name in {"parity", "gate"}:
                        (root / stage.outputs[0]).unlink(missing_ok=True)
                    self.save()
                    log("stage_started", run_id=root.name, stage=name)
                    self.execute(name)
                    paths = outputs_for(stage, root)
                    if not paths:
                        raise ValueError(f"{name} produced no artifacts")
                    records[name].update(status="produced", files={path: digest(root / path) for path in paths})
                    self.save()
                tracker.stage(name, records[name]["files"])
                records[name].pop("error", None)
                records[name].update(status="completed", finished_at=timestamp())
                self.save()
                log("stage_completed", run_id=root.name, stage=name)
            except BaseException as error:
                if name in {"parity", "gate"} and (root / stage.outputs[0]).is_file():
                    try:
                        tracker.stage(name, [path for path in stage.outputs if (root / path).is_file()])
                    except Exception as tracking_error:
                        log("tracking_report_failed", stage=name, error=type(tracking_error).__name__)
                status = "cancelled" if isinstance(error, KeyboardInterrupt) else "failed"
                entry = records.setdefault(name, {})
                if entry.get("status") != "produced":
                    entry["status"] = status
                entry["error"] = str(error) or type(error).__name__
                self.state.update(status=status, updated_at=timestamp())
                self.save()
                tracker.finish("KILLED" if status == "cancelled" else "FAILED")
                raise
            finally:
                replay = False
        self.state.update(status="completed", updated_at=timestamp())
        self.save()
        tracker.finish("FINISHED")
