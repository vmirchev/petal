"""Look up sourced cat-toxicity findings for a recognized top prediction."""

from functools import lru_cache
import json
from pathlib import Path

CATALOG_PATH = Path(__file__).resolve().parents[1] / "data" / "toxicity_findings.json"
VALID_FINDINGS = {"known_risk", "reported_non_toxic", "unknown"}


@lru_cache(maxsize=1)
def catalog_by_name() -> dict[str, dict]:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    plants = catalog["plants"]
    if not plants or len({plant["class_name"] for plant in plants}) != len(plants):
        raise ValueError("Invalid toxicity catalog labels")
    for plant in plants:
        if plant["toxicity_finding"] not in VALID_FINDINGS:
            raise ValueError("Invalid toxicity finding")
    return {plant["class_name"]: plant for plant in plants}


def toxicity_for_result(status: str, recognition_status: str | None, predictions: list[dict] | None) -> dict | None:
    if status != "completed" or recognition_status != "recognized" or not predictions:
        return None
    name = predictions[0].get("class_name")
    if not isinstance(name, str):
        return None
    plant = catalog_by_name().get(name)
    if plant is None:
        return {"plant_name": name, "finding": "unknown", "evidence": [], "review_date": None}
    return {
        "plant_name": name,
        "finding": plant["toxicity_finding"],
        "evidence": [
            {"source": item["source"], "url": item["url"], "summary": item["summary"]}
            for item in plant["evidence"]
        ],
        "review_date": plant["review_date"],
    }
