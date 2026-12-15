"""Loading and inference for a versioned ONNX deployment bundle."""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image

from .energy import energy
from .preprocessing import preprocess_image


ENERGY_CALIBRATION_FILE = "energy_calibration.json"


@dataclass(frozen=True)
class Prediction:
    class_index: int
    class_name: str
    confidence: float


@dataclass(frozen=True)
class Classification:
    recognition_status: str
    energy_score: float | None
    energy_threshold: float | None
    predictions: list[Prediction]


class OnnxFlowerClassifier:
    """An ONNX Runtime classifier paired with its exported preprocessing metadata."""

    standard_energy = False
    energy_temperature = 1.0

    def __init__(self, bundle_dir: Path, *, require_calibration: bool = True) -> None:
        self.bundle_dir = bundle_dir
        model_path = bundle_dir / "model.onnx"
        mapping_path = bundle_dir / "labels.json"
        if not mapping_path.is_file():
            mapping_path = bundle_dir / "class_mapping.json"
        preprocessing_path = bundle_dir / "preprocessing.json"
        missing = [str(path) for path in (model_path, mapping_path, preprocessing_path) if not path.is_file()]
        if missing:
            raise FileNotFoundError("Incomplete ONNX deployment bundle. Missing: " + ", ".join(missing))

        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        self.classes = self._read_classes(mapping)
        if not self.classes or any(not name.strip() for name in self.classes) or len(set(self.classes)) != len(self.classes):
            raise ValueError("Class labels must be nonempty and unique")
        self.preprocessing = json.loads(preprocessing_path.read_text(encoding="utf-8"))
        self.preprocessing_sha256 = hashlib.sha256(preprocessing_path.read_bytes()).hexdigest()
        metadata_path = bundle_dir / "metadata.json"
        if not metadata_path.is_file():
            metadata_path = bundle_dir / "model_metadata.json"
        self.metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
        class_digest = hashlib.sha256(json.dumps(self.classes).encode("utf-8")).hexdigest()
        run_name = self.metadata.get("source_run_name") or self.metadata.get("model_architecture", "unknown")
        self.class_list_version = f"{run_name}:{class_digest}"
        self.energy_threshold = self._read_energy_threshold(require_calibration)
        self.height, self.width = self._read_image_size(self.preprocessing)
        if np.any(np.asarray(self.preprocessing["std"]) <= 0):
            raise ValueError("preprocessing.json contains a zero standard deviation")

        options = ort.SessionOptions()
        threads = os.environ.get("ORT_INTRA_OP_NUM_THREADS")
        if threads:
            options.intra_op_num_threads = int(threads)
        self.session = ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        output = self.session.get_outputs()[0]
        self.output_name = output.name
        if len(output.shape) != 2 or (isinstance(output.shape[1], int) and output.shape[1] != len(self.classes)):
            raise ValueError("ONNX output shape does not match class_mapping.json")

    def _read_energy_threshold(self, required: bool) -> float | None:
        """Bind the cutoff to the exact exported run and class order."""
        if not required:
            return None  # The calibration script must work before a cutoff exists.
        bundled = self.bundle_dir / "energy_config.json"
        if not bundled.is_file():
            if self.metadata.get("model_architecture") != "siglip2":
                return None
            bundled = self.bundle_dir / ENERGY_CALIBRATION_FILE
        path = bundled if bundled.exists() else Path(__file__).resolve().parent / "calibrations" / "siglip2_energy.json"
        if not path.is_file():
            raise FileNotFoundError(f"SigLIP2 energy calibration is missing: {path}")
        calibration = json.loads(path.read_text(encoding="utf-8"))
        if (calibration.get("source_run_name") != self.metadata.get("source_run_name")
                or calibration.get("dataset_version") != self.metadata.get("dataset_version")
                or calibration.get("class_order") != self.classes
                or calibration.get("score") not in {"logsumexp_logits", "negative_temperature_logsumexp"}):
            raise ValueError("Energy calibration does not match the ONNX bundle")
        if path == bundled and calibration.get("preprocessing_sha256") != self.preprocessing_sha256:
            raise ValueError("Energy calibration does not match bundle preprocessing")
        if calibration["score"] == "negative_temperature_logsumexp":
            self.standard_energy = True
            temperature = calibration.get("temperature")
            if not isinstance(temperature, (int, float)) or not math.isfinite(temperature) or temperature <= 0:
                raise ValueError("Energy temperature is invalid")
            self.energy_temperature = float(temperature)
            if calibration.get("dataset_revision") != self.metadata.get("dataset_revision"):
                raise ValueError("Energy calibration does not match bundle dataset revision")
        threshold = calibration.get("threshold")
        if not isinstance(threshold, (int, float)) or not math.isfinite(threshold):
            raise ValueError("Energy calibration threshold is invalid")
        return float(threshold)

    @property
    def model_info(self) -> dict[str, str | None]:
        """Stable model identifiers saved by the ONNX export notebook."""
        return {
            "architecture": self.metadata.get("model_architecture", "unknown"),
            "source_run_name": self.metadata.get("source_run_name"),
        }

    @staticmethod
    def _read_classes(mapping: dict) -> list[str]:
        classes = mapping.get("index_to_class")
        if isinstance(classes, list):
            if all(isinstance(name, str) for name in classes):
                return classes
        if isinstance(classes, dict):
            if not all(isinstance(name, str) for name in classes.values()):
                raise ValueError("Class labels must be strings")
            indices = sorted((int(index), name) for index, name in classes.items())
            if [index for index, _ in indices] != list(range(len(indices))):
                raise ValueError("class_mapping.json must have consecutive class indices")
            return [name for _, name in indices]
        raise ValueError("class_mapping.json must define index_to_class")

    @staticmethod
    def _read_image_size(preprocessing: dict) -> tuple[int, int]:
        size = preprocessing.get("input_size")
        if not isinstance(size, list) or len(size) != 3 or size[0] != 3:
            raise ValueError("preprocessing.json input_size must be [3, height, width]")
        return int(size[1]), int(size[2])

    def preprocess(self, image: Image.Image) -> np.ndarray:
        """Match the deployment export's Resize(short side) then CenterCrop transform."""
        return preprocess_image(image, self.preprocessing)

    @staticmethod
    def energy_score(logits: np.ndarray) -> float:
        maximum = float(np.max(logits))
        return maximum + math.log(float(np.exp(logits - maximum).sum()))

    def classify(self, image: Image.Image, top_k: int = 3) -> Classification:
        pixels = self.preprocess(image)
        logits = self.session.run([self.output_name], {self.input_name: pixels})[0][0].astype(np.float64)
        if logits.shape[0] != len(self.classes):
            raise RuntimeError("ONNX output class count does not match class_mapping.json")
        if not np.isfinite(logits).all():
            raise RuntimeError("ONNX output contains non-finite logits")
        threshold = self.energy_threshold
        if threshold is not None:
            if self.standard_energy:
                # The API's downstream worker expects lower reported scores to mean unknown.
                score = -float(energy(logits, self.energy_temperature))
                threshold = -threshold
            else:
                score = self.energy_score(logits)
            if score < threshold:
                return Classification("unknown", score, threshold, [])
            recognition_status = "recognized"
        else:
            score = None
            recognition_status = "not_evaluated"
        probabilities = np.exp(logits - np.max(logits))
        probabilities /= probabilities.sum()
        selected = np.argsort(probabilities)[::-1][: min(top_k, len(self.classes))]
        predictions = [Prediction(int(index), self.classes[int(index)], float(probabilities[index])) for index in selected]
        return Classification(recognition_status, score, threshold, predictions)

    def predict(self, image: Image.Image, top_k: int = 3) -> list[Prediction]:
        """Compatibility helper: unknown images have no user-facing predictions."""
        return self.classify(image, top_k).predictions
