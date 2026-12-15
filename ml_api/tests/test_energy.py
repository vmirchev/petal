"""The unknown decision must hide the guessed species below the cutoff."""

import unittest

import numpy as np

from app.inference import OnnxFlowerClassifier


class Session:
    def __init__(self, logits):
        self.logits = np.asarray(logits, dtype=np.float32)[None, :]

    def run(self, outputs, inputs):
        return [self.logits]


class EnergyDecisionTest(unittest.TestCase):
    def classifier(self, logits):
        classifier = OnnxFlowerClassifier.__new__(OnnxFlowerClassifier)
        classifier.classes = [str(index) for index in range(18)]
        classifier.energy_threshold = 3.391984993585834
        classifier.input_name = "pixel_values"
        classifier.output_name = "logits"
        classifier.preprocess = lambda image: np.zeros((1, 3, 224, 224), dtype=np.float32)
        classifier.session = Session(logits)
        return classifier

    def test_low_energy_hides_predictions(self):
        result = self.classifier([-10.0] * 18).classify(None)
        self.assertEqual(result.recognition_status, "unknown")
        self.assertEqual(result.predictions, [])
        self.assertLess(result.energy_score, result.energy_threshold)

    def test_high_energy_returns_predictions(self):
        result = self.classifier([10.0] + [0.0] * 17).classify(None)
        self.assertEqual(result.recognition_status, "recognized")
        self.assertEqual(result.predictions[0].class_name, "0")
        self.assertGreaterEqual(result.energy_score, result.energy_threshold)

    def test_pipeline_bundle_keeps_api_score_direction(self):
        classifier = self.classifier([-10.0] * 18)
        classifier.standard_energy = True
        classifier.energy_temperature = 2.0
        classifier.energy_threshold = -3.0
        result = classifier.classify(None)
        self.assertEqual(result.recognition_status, "unknown")
        self.assertLess(result.energy_score, result.energy_threshold)
        self.assertEqual(result.energy_threshold, 3.0)


if __name__ == "__main__":
    unittest.main()
