"""Checks that source drift and missing evidence cannot produce safety claims."""

import unittest

from toxicity.extract_findings import SourceFormatError, build_catalog, parse_fda, parse_review, retain_manual_entries


FDA = """
<article id="main-content"><h2>Highly Toxic Lilies for Cats</h2></article>
<table summary="Most Dangerous Lilies for Cats"><tr><td>Daylily</td><td><em>Hemerocallis</em> species</td></tr></table>
<time datetime="2021-09-16T05:02:00Z">09/16/2021</time>
"""

REVIEW_HEAD = """
<meta name="citation_publication_date" content="2020/08/07">
<meta name="citation_doi" content="10.3389/fvets.2020.00487">
"""
REVIEW_SECTIONS = """
<div id="s1"><h2>Introduction</h2></div>
<div id="s2"><h2>Anthurium Spp.</h2></div>
<div id="s3"><h2>Aucuba Japonica</h2></div>
<div id="s4"><h2>Cycas Revoluta</h2></div>
<div id="s5"><h2><i>Cyclamen</i> Spp.</h2><p>Contains toxic terpenoid saponins.</p><p>Ingestion of this plant causes illness.</p></div>
<div id="s6"><h2>Dieffenbachia Spp.</h2><p>Ingestion of stems or leaves causes irritation. Cats are particularly sensitive.</p></div>
<div id="s7"><h2>Dracaena Marginata</h2></div>
<div id="s8"><h2>Euphorbia Pulcherrima</h2><p>Milky latex is a strong irritant.</p></div>
<div id="s9"><h2>Ficus Benjamina</h2></div>
<div id="s10"><h2>Lilium Spp.</h2></div>
<div id="s11"><h2>Nandina Domestica</h2></div>
<div id="s12"><h2>Rhododendron Spp.</h2></div>
<div id="s13"><h2>Spathiphyllum Spp.</h2><p>If ingested, oral irritation and vomiting can occur.</p></div>
"""


class ExtractionTests(unittest.TestCase):
    def test_supported_findings_and_unknown_remain_distinct(self) -> None:
        mapping = {"index_to_class": ["hemerocallis", "cyclamen", "saintpaulia"]}
        result = build_catalog(mapping, FDA, REVIEW_HEAD + REVIEW_SECTIONS, "2026-09-28")
        self.assertEqual([item["toxicity_finding"] for item in result["plants"]],
                         ["known_risk", "known_risk", "unknown"])
        self.assertEqual(result["plants"][0]["evidence"][0]["source"], "fda_lilies")
        self.assertEqual(result["plants"][2]["evidence"], [])
        self.assertIsNone(result["plants"][0]["human_review_date"])

    def test_fda_table_change_fails_closed(self) -> None:
        with self.assertRaises(SourceFormatError):
            parse_fda(FDA.replace("Hemerocallis", "Different plant"))

    def test_review_wording_change_fails_closed(self) -> None:
        with self.assertRaises(SourceFormatError):
            parse_review(REVIEW_HEAD + REVIEW_SECTIONS.replace("Cats are particularly sensitive.", ""))

    def test_manual_entry_survives_class_order_changes(self) -> None:
        mapping = {"index_to_class": ["hemerocallis", "saintpaulia"]}
        previous = build_catalog(mapping, FDA, REVIEW_HEAD + REVIEW_SECTIONS, "2026-09-28")
        previous["plants"][1].update({
            "toxicity_finding": "reported_non_toxic",
            "evidence": [{"source": "manual_review", "url": "https://example.org/plant", "finding": "reported_non_toxic"}],
            "review_date": "2026-09-28",
            "review_method": "manual_entry",
            "human_review_date": "2026-09-28",
        })
        refreshed = build_catalog(mapping, FDA, REVIEW_HEAD + REVIEW_SECTIONS, "2026-09-29")
        retained = retain_manual_entries(refreshed, previous)
        self.assertEqual(retained["plants"][1]["toxicity_finding"], "reported_non_toxic")
        self.assertEqual(retained["plants"][1]["review_date"], "2026-09-28")
        changed = build_catalog({"index_to_class": ["saintpaulia", "hemerocallis", "new plant"]}, FDA,
                                REVIEW_HEAD + REVIEW_SECTIONS, "2026-09-29")
        changed_plants = retain_manual_entries(changed, previous)["plants"]
        self.assertEqual(changed_plants[0]["class_index"], 0)
        self.assertEqual(changed_plants[0]["toxicity_finding"], "reported_non_toxic")
        self.assertEqual(changed_plants[2]["toxicity_finding"], "unknown")

    def test_sourced_entry_survives_refresh_without_human_review_date(self) -> None:
        mapping = {"index_to_class": ["tulipa"]}
        previous = build_catalog(mapping, FDA, REVIEW_HEAD + REVIEW_SECTIONS, "2026-09-28")
        url = "https://example.org/tulip"
        previous["sources"]["curated_source"] = {"url": url}
        previous["plants"][0].update({
            "toxicity_finding": "known_risk",
            "evidence": [{"source": "curated_source", "url": url, "finding": "known_risk"}],
            "review_method": "manual_entry",
        })
        refreshed = build_catalog(mapping, FDA, REVIEW_HEAD + REVIEW_SECTIONS, "2026-09-29")
        retained = retain_manual_entries(refreshed, previous)
        self.assertEqual(retained["plants"][0], previous["plants"][0])
        self.assertEqual(retained["sources"]["curated_source"], {"url": url})


if __name__ == "__main__":
    unittest.main()
