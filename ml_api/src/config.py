"""Typed configuration shared by the driver and worker."""
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from math import isfinite
from pathlib import Path
import re
from types import UnionType
from typing import get_args, get_origin, get_type_hints
from urllib.parse import urlsplit

import yaml


@dataclass
class Project:
    name: str = "plant-classifier"
    seed: int = 42


@dataclass
class Dataset:
    repository: str = "vmmirchev/ornamental-plants-23"
    revision: str | None = "19841dc502bfaaf15f0310a96078b467826281a4"
    version: str = "v20261208_132536"
    train_split: str = "train"
    validation_split: str = "val"
    test_split: str = "test"
    expected_counts: list[int] = field(default_factory=lambda: [1168, 146, 147])

    @property
    def splits(self):
        return {"train": self.train_split, "validation": self.validation_split, "test": self.test_split}


@dataclass
class Model:
    architecture: str = "siglip2"
    pretrained_id: str = "google/siglip2-base-patch16-224"
    revision: str | None = "75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2"
    freeze_backbone: bool = True
    num_classes: int = 23


@dataclass
class Training:
    epochs: int = 15
    batch_size: int = 32
    learning_rate: float = 0.0003
    weight_decay: float = 0.0001
    num_workers: int = 2
    mixed_precision: bool = False
    checkpoint_every_epoch: bool = True


@dataclass
class Execution:
    backend: str = "local"
    timeout_minutes: int = 120
    max_retries: int = 0


@dataclass
class Local:
    device: str = "auto"


@dataclass
class Colab:
    gpu: str = "T4"
    auth: str = "oauth2"


@dataclass
class Modal:
    gpu: str = "L4"
    cpu: float = 4
    memory_mb: int = 8192
    timeout_seconds: int = 7200
    secret_name: str | None = None
    cache_volume: str | None = None


@dataclass
class Vast:
    gpu_name: str = "RTX_4090"
    gpu_count: int = 1
    min_vram_gb: float = 24
    max_hourly_price_usd: float = 0.50
    disk_gb: int = 40
    min_reliability: float = 0.98
    image: str = "pytorch/pytorch:2.8.0-cuda12.8-cudnn9-runtime"
    ssh_identity: str | None = None
    ssh_ready_seconds: int = 600
    min_cuda_version: str = "12.8"


@dataclass
class Backends:
    local: Local = field(default_factory=Local)
    colab: Colab = field(default_factory=Colab)
    modal: Modal = field(default_factory=Modal)
    vastai: Vast = field(default_factory=Vast)


@dataclass
class Onnx:
    opset: int = 18
    atol: float = 0.002
    rtol: float = 0.001
    provider: str = "CPUExecutionProvider"


@dataclass
class Energy:
    temperature: float = 1.0
    threshold_strategy: str = "target_id_tpr"
    target_id_tpr: float = 0.95
    calibration_dir: str = "ood/v20261208_132536/unknown_dev"
    test_dir: str = "ood/v20261208_132536/unknown_test"
    ood_repository: str | None = None
    ood_revision: str | None = None


@dataclass
class Gates:
    min_accuracy: float | None = None
    min_macro_f1: float | None = None
    min_ood_auroc: float | None = None
    max_ood_fpr: float | None = None
    require_onnx_parity: bool = True
    compare_current: bool = False


@dataclass
class Storage:
    artifact_root: str = "artifacts"
    uri: str | None = None
    release_root: str = "models/pipeline"


@dataclass
class Tracking:
    enabled: bool = True
    provider: str = "mlflow"
    experiment_name: str = "plant-fetcher-classifier"
    dagshub_repository: str = "velimir.mirchev/cat-safe-flower-classifier"
    log_artifacts: bool = True


@dataclass
class Deployment:
    enabled: bool = False
    compose_file: str | None = None
    rollout_timeout_seconds: int = 180


@dataclass
class Config:
    project: Project = field(default_factory=Project)
    dataset: Dataset = field(default_factory=Dataset)
    model: Model = field(default_factory=Model)
    training: Training = field(default_factory=Training)
    execution: Execution = field(default_factory=Execution)
    backends: Backends = field(default_factory=Backends)
    onnx: Onnx = field(default_factory=Onnx)
    energy: Energy = field(default_factory=Energy)
    quality_gates: Gates = field(default_factory=Gates)
    storage: Storage = field(default_factory=Storage)
    tracking: Tracking = field(default_factory=Tracking)
    deployment: Deployment = field(default_factory=Deployment)

    def validate(self):
        def require(condition, message):
            if not condition:
                raise ValueError(message)

        require(self.execution.backend in {"local", "colab", "modal", "vastai"}, "Unknown execution backend")
        require(self.backends.local.device in {"auto", "cpu", "cuda", "mps"}, "Invalid local device")
        require(self.backends.colab.auth in {"oauth2", "adc"}, "Invalid Colab authentication method")
        require(self.backends.colab.gpu in {"T4", "L4", "A100", "H100", "G4"}, "Invalid Colab GPU")
        require(bool(self.backends.modal.gpu.strip()), "Modal GPU is required")
        vast = self.backends.vastai
        require(bool(re.fullmatch(r"[A-Za-z0-9_]+", vast.gpu_name)), "Invalid Vast GPU name")
        require(0 < vast.min_reliability <= 1, "Invalid Vast reliability")
        require(bool(re.fullmatch(r"[0-9]+\.[0-9]+", vast.min_cuda_version)), "Invalid Vast CUDA version")
        positive = [self.training.epochs, self.training.batch_size, self.training.learning_rate,
                    self.execution.timeout_minutes, self.model.num_classes, self.onnx.opset,
                    self.energy.temperature, self.backends.modal.cpu, self.backends.modal.memory_mb,
                    self.backends.modal.timeout_seconds, vast.min_vram_gb, vast.gpu_count,
                    vast.disk_gb, vast.max_hourly_price_usd, vast.ssh_ready_seconds,
                    self.deployment.rollout_timeout_seconds]
        require(all(isfinite(n) and n > 0 for n in positive), "Training, timeout and resource limits must be positive")
        require(vast.gpu_count == 1, "The single-device training entry point requires one Vast GPU")
        require(self.model.architecture in {"siglip2", "dinov3", "tinynext"} and self.model.num_classes >= 2,
                "Expected a SigLIP2, DINOv3, or TinyNeXt classifier with at least two classes")
        require(bool(self.dataset.repository and self.dataset.version and self.model.pretrained_id), "Dataset and model identifiers are required")
        require(0 <= self.project.seed < 2**32 and self.training.num_workers >= 0 and self.execution.max_retries >= 0,
                "Invalid seed, worker count or retry count")
        require(all(isfinite(n) and n >= 0 for n in (self.training.weight_decay, self.onnx.atol, self.onnx.rtol)),
                "Invalid weight decay or parity tolerance")
        require(len(self.dataset.expected_counts) == 3 and all(n > 0 for n in self.dataset.expected_counts),
                "Provide three positive expected split counts")
        names = list(self.dataset.splits.values())
        require(len(set(names)) == 3 and all(re.fullmatch(r"[\w-]+", n) for n in names), "Dataset split folders must be distinct")
        require(self.energy.threshold_strategy in {"target_id_tpr", "balanced_accuracy"}, "Unknown threshold strategy")
        require(0 < self.energy.target_id_tpr <= 1, "Energy target_id_tpr must be in (0, 1]")
        if self.energy.ood_repository is not None:
            require(bool(re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", self.energy.ood_repository)),
                    "energy.ood_repository must use Hugging Face owner/name format")
        else:
            require(self.energy.ood_revision is None, "energy.ood_revision requires energy.ood_repository")
            require(Path(self.energy.calibration_dir).resolve() != Path(self.energy.test_dir).resolve(),
                    "OOD calibration and test directories must be distinct")
        require(self.onnx.provider == "CPUExecutionProvider", "The production service requires CPUExecutionProvider")
        require(self.tracking.provider == "mlflow", "The supported tracking provider is MLflow")
        for value in self.thresholds.values():
            require(value is None or 0 <= value <= 1, "Quality thresholds must be in [0, 1]")
        if self.deployment.enabled:
            require(all(value is not None for value in self.thresholds.values())
                    and self.quality_gates.require_onnx_parity,
                    "Deployment requires all four explicit quality thresholds and ONNX parity")
        if self.storage.uri:
            uri = urlsplit(self.storage.uri)
            require(uri.scheme == "s3" and bool(uri.hostname) and uri.netloc == uri.hostname
                    and not uri.query and not uri.fragment and ".." not in uri.path.split("/"),
                    "storage.uri must be an s3://bucket/prefix URI")
        require(bool(self.storage.artifact_root and self.storage.release_root), "Artifact and release roots are required")

    @property
    def thresholds(self):
        q = self.quality_gates
        return {key: getattr(q, key) for key in ("min_accuracy", "min_macro_f1", "min_ood_auroc", "max_ood_fpr")}


def _parse(kind, value, path):
    if is_dataclass(kind):
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be a mapping")
        hints = get_type_hints(kind)
        extra = value.keys() - {item.name for item in fields(kind)}
        if extra:
            raise ValueError(f"Unknown settings in {path}: {sorted(map(str, extra))}")
        return kind(**{key: _parse(hints[key], item, f"{path}.{key}") for key, item in value.items()})
    if get_origin(kind) is UnionType:
        if value is None:
            return None
        return _parse(get_args(kind)[0], value, path)
    if get_origin(kind) is list and isinstance(value, list):
        return [_parse(get_args(kind)[0], item, path) for item in value]
    if type(value) is kind or (kind is float and type(value) is int):
        return value
    raise ValueError(f"Invalid value type for {path}")


def load_config(path):
    return _parse(Config, yaml.safe_load(Path(path).read_text()), "config")


def static_config(config):
    """Settings that bind artifacts and checkpoints to the original run."""
    payload = asdict(config)
    for name in ("execution", "backends", "tracking", "deployment"):
        del payload[name]
    del payload["storage"]["uri"]
    for name in ("dataset", "model"):
        del payload[name]["revision"]
    energy = payload["energy"]
    del energy["ood_revision"]
    if energy["ood_repository"] is None:
        del energy["ood_repository"]
    else:
        del energy["calibration_dir"], energy["test_dir"]
    return payload


def config_yaml(config):
    return yaml.safe_dump(asdict(config), sort_keys=False)
