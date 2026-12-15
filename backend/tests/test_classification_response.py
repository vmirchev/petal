"""The worker must persist an unknown result without a guessed species."""

import unittest

from app.workers.classification import validate_classification_response


def result(status: str, score: float, predictions: list[dict]) -> dict:
    return {
        "model": {"architecture": "siglip2", "source_run_name": "run"},
        "recognition_status": status,
        "energy_score": score,
        "energy_threshold": 3.391984993585834,
        "predictions": predictions,
    }


class ClassificationResponseTest(unittest.TestCase):
    def test_unknown_can_have_no_predictions(self) -> None:
        payload = result("unknown", 2.0, [])
        self.assertIs(validate_classification_response(payload), payload)

    def test_unknown_cannot_expose_guessed_species(self) -> None:
        with self.assertRaisesRegex(ValueError, "disagree"):
            validate_classification_response(result("unknown", 2.0, [{"class_name": "aloe vera", "confidence": 0.9}]))

    def test_score_must_agree_with_status(self) -> None:
        with self.assertRaisesRegex(ValueError, "disagree"):
            validate_classification_response(result("recognized", 2.0, [{"class_name": "aloe vera", "confidence": 0.9}]))
