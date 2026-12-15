"""A toxicity finding must depend on a completed, recognized top label."""

import hashlib
import json
from pathlib import Path
import unittest

from app.services.toxicity import CATALOG_PATH, toxicity_for_result


class ToxicityLookupTest(unittest.TestCase):
    def test_known_risk_and_non_toxic_listing_have_sources(self) -> None:
        for name, expected in [("hemerocallis", "known_risk"), ("phalaenopsis", "reported_non_toxic")]:
            result = toxicity_for_result("completed", "recognized", [{"class_name": name, "confidence": 0.9}])
            self.assertEqual(result["finding"], expected)
            self.assertTrue(result["evidence"])
            self.assertTrue(all(item["url"].startswith("https://") for item in result["evidence"]))

    def test_unknown_or_unevaluated_never_gets_a_verdict(self) -> None:
        predictions = [{"class_name": "hemerocallis", "confidence": 0.9}]
        self.assertIsNone(toxicity_for_result("completed", "unknown", predictions))
        self.assertIsNone(toxicity_for_result("completed", "not_evaluated", predictions))
        self.assertIsNone(toxicity_for_result("processing", "recognized", predictions))
        self.assertEqual(toxicity_for_result("completed", "recognized", [{"class_name": "new plant"}])["finding"], "unknown")

    def test_bundled_catalog_preserves_curated_labels(self) -> None:
        root = Path(__file__).resolve().parents[2]
        canonical = root / "toxicity/findings.json"
        self.assertEqual(CATALOG_PATH.read_bytes(), canonical.read_bytes())
        catalog = json.loads(CATALOG_PATH.read_text())
        names = [item["class_name"] for item in catalog["plants"]]
        digest = hashlib.sha256(json.dumps(names, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(catalog["class_mapping_sha256"], digest)
        self.assertEqual([item["class_index"] for item in catalog["plants"]], list(range(len(names))))


if __name__ == "__main__":
    unittest.main()
