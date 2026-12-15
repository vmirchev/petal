"""Verify that a changed class set carries its own calibration."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from app.inference import ENERGY_CALIBRATION_FILE, OnnxFlowerClassifier


class BundleCalibrationTests(unittest.TestCase):
    def test_dinov3_applies_bundled_energy_calibration(self):
        labels = ["rose", "tulip"]
        metadata = {"source_run_name": "dino", "dataset_version": "v2", "dataset_revision": "revision",
                    "model_architecture": "dinov3"}
        preprocessing = json.dumps({"input_size": [3, 224, 224], "mean": [0.5] * 3, "std": [0.5] * 3})
        calibration = {"source_run_name": "dino", "dataset_version": "v2", "dataset_revision": "revision",
                       "class_order": labels, "preprocessing_sha256": hashlib.sha256(preprocessing.encode()).hexdigest(),
                       "score": "negative_temperature_logsumexp", "temperature": 1.0, "threshold": -3.0}
        with TemporaryDirectory() as directory, patch("app.inference.ort.InferenceSession") as create_session:
            bundle = Path(directory)
            (bundle / "model.onnx").touch()
            (bundle / "metadata.json").write_text(json.dumps(metadata))
            (bundle / "labels.json").write_text(json.dumps({"index_to_class": labels}))
            (bundle / "preprocessing.json").write_text(preprocessing)
            calibration_path = bundle / "energy_config.json"
            calibration_path.write_text(json.dumps(calibration))
            session = create_session.return_value
            session.get_inputs.return_value = [SimpleNamespace(name="pixels")]
            session.get_outputs.return_value = [SimpleNamespace(name="logits", shape=[1, 2])]
            classifier = OnnxFlowerClassifier(bundle)
            self.assertEqual(classifier.energy_threshold, -3.0)
            image = Image.new("RGB", (224, 224))
            session.run.return_value = [np.array([[0.0, 0.0]])]
            self.assertEqual(classifier.classify(image).recognition_status, "unknown")
            session.run.return_value = [np.array([[4.0, 0.0]])]
            self.assertEqual(classifier.classify(image).recognition_status, "recognized")

            calibration["dataset_revision"] = "different-revision"
            calibration_path.write_text(json.dumps(calibration))
            with self.assertRaisesRegex(ValueError, "calibration does not match bundle dataset revision"):
                OnnxFlowerClassifier(bundle)
            calibration_path.unlink()
            self.assertIsNone(OnnxFlowerClassifier(bundle).energy_threshold)

    def test_expanded_model_matches_its_calibration_and_output_width(self):
        labels = [f"plant {index}" for index in range(24)]
        metadata = {"source_run_name": "candidate", "dataset_version": "v2", "model_architecture": "siglip2"}
        preprocessing = json.dumps({"input_size": [3, 224, 224], "mean": [0.5] * 3, "std": [0.5] * 3})
        calibration = {
            "source_run_name": "candidate", "dataset_version": "v2", "class_order": labels,
            "preprocessing_sha256": hashlib.sha256(preprocessing.encode()).hexdigest(),
            "score": "logsumexp_logits", "threshold": 3.5,
        }
        with TemporaryDirectory() as directory:
            bundle = Path(directory)
            (bundle / "model.onnx").touch()
            (bundle / "model_metadata.json").write_text(json.dumps(metadata))
            (bundle / "class_mapping.json").write_text(json.dumps({"index_to_class": labels}))
            (bundle / "preprocessing.json").write_text(preprocessing)
            calibration_path = bundle / ENERGY_CALIBRATION_FILE
            calibration_path.write_text(json.dumps(calibration))
            with patch("app.inference.ort.InferenceSession") as create_session:
                session = create_session.return_value
                session.get_inputs.return_value = [SimpleNamespace(name="pixels")]
                session.get_outputs.return_value = [SimpleNamespace(name="logits", shape=["batch", len(labels)])]
                classifier = OnnxFlowerClassifier(bundle)
                self.assertEqual(classifier.classes, labels)
                self.assertEqual(classifier.energy_threshold, 3.5)
                self.assertTrue(classifier.class_list_version.startswith("candidate:"))

                session.get_outputs.return_value[0].shape = ["batch", 18]
                with self.assertRaisesRegex(ValueError, "ONNX output shape"):
                    OnnxFlowerClassifier(bundle)
                calibration["class_order"] = list(reversed(labels))
                calibration_path.write_text(json.dumps(calibration))
                with self.assertRaisesRegex(ValueError, "calibration does not match"):
                    OnnxFlowerClassifier(bundle)
