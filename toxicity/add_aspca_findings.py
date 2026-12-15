"""Add individually checked ASPCA cat findings to the current model catalog.

This is a curated source list. Recheck each linked page before refreshing it.
The review date records a source check, not veterinary verification.
"""

from datetime import date
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "toxicity/findings.json"
BUNDLED_CATALOG = ROOT / "backend/app/data/toxicity_findings.json"
BASE = "https://www.aspca.org/pet-care/aspca-poison-control/toxic-and-non-toxic-plants/"

# class: (ASPCA page, cat finding, wording tied to that page)
FINDINGS = {
    "aglaonema": ("chinese-evergreen", "known_risk", "ASPCA lists Aglaonema modestum as toxic to cats; the model identifies the genus only."),
    "aloe vera": ("aloe", "known_risk", "ASPCA lists Aloe vera as toxic to cats."),
    "chamaedorea elegans": ("chamaedorea", "reported_non_toxic", "ASPCA lists Chamaedorea elegans as non-toxic to cats."),
    "chlorophytum comosum": ("spider-plant", "reported_non_toxic", "ASPCA lists Chlorophytum comosum as non-toxic to cats."),
    "chrysanthemum": ("chrysanthemum", "known_risk", "ASPCA lists Chrysanthemum species as toxic to cats."),
    "crassula ovata": ("https://www.aspca.org/news/are-succulents-safe-have-around-pets", "known_risk", "ASPCA identifies Crassula ovata (jade plant) as toxic to pets."),
    "cyclamen": ("cyclamen", "known_risk", "ASPCA lists Cyclamen species as toxic to cats."),
    "dieffenbachia": ("dieffenbachia", "known_risk", "ASPCA lists Dieffenbachia as toxic to cats."),
    "epipremnum aureum": ("devils-ivy", "known_risk", "ASPCA lists Epipremnum aureum as toxic to cats."),
    "euphorbia pulcherrima": ("poinsettia", "known_risk", "ASPCA lists poinsettia as an irritant to cats and says its toxicity is generally overrated."),
    "hemerocallis": ("day-lilies-many-varieties", "known_risk", "ASPCA lists Hemerocallis species as toxic to cats; see the FDA source for the kidney risk."),
    "monstera deliciosa": ("ceriman", "known_risk", "ASPCA lists Monstera deliciosa as toxic to cats."),
    "narcissus": ("narcissus", "known_risk", "ASPCA lists Narcissus species as toxic to cats."),
    "nephrolepis exaltata": ("feather-palm", "reported_non_toxic", "ASPCA lists Nephrolepis exaltata as non-toxic to cats."),
    "phalaenopsis": ("phalaenopsis-orchid", "reported_non_toxic", "ASPCA lists Phalaenopsis species as non-toxic to cats."),
    "philodendron hederaceum": ("heartleaf-philodendron", "known_risk", "ASPCA lists Philodendron hederaceum as toxic to cats."),
    "saintpaulia": ("african-violet", "reported_non_toxic", "ASPCA lists Saintpaulia species as non-toxic to cats."),
    "spathiphyllum": ("peace-lily", "known_risk", "ASPCA lists Spathiphyllum as toxic to cats; this is an oral irritant, not a true lily kidney toxin."),
}


def main() -> None:
    catalog = json.loads(CATALOG.read_text())
    names = [plant["class_name"] for plant in catalog["plants"]]
    expected_hash = hashlib.sha256(json.dumps(names, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if catalog["class_mapping_sha256"] != expected_hash or len(set(names)) != len(names):
        raise ValueError("Invalid catalog class mapping")
    today = date.today().isoformat()
    catalog["sources"]["aspca_cat_plants"] = {
        "url": "https://www.aspca.org/pet-care/animal-poison-control/cats-plant-list",
        "review_date": today,
        "note": "ASPCA list is not exhaustive; non-toxic does not mean safe to eat.",
    }
    for index, plant in enumerate(catalog["plants"]):
        name = plant["class_name"]
        if plant["class_index"] != index:
            raise ValueError("Invalid catalog class order")
        if name not in FINDINGS:
            continue
        slug, status, summary = FINDINGS[name]
        other_evidence = [entry for entry in plant["evidence"] if entry["source"] != "aspca_cat_plants"]
        plant.update({
            "toxicity_finding": status,
            "evidence": other_evidence + [{
                "source": "aspca_cat_plants", "url": slug if slug.startswith("https://") else BASE + slug,
                "section": "Cat toxicity listing",
                "finding": status, "summary": summary,
            }],
            "review_date": today,
            "review_method": "manual_entry",
            "human_review_date": today,
        })
    output = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    CATALOG.write_text(output)
    BUNDLED_CATALOG.parent.mkdir(parents=True, exist_ok=True)
    BUNDLED_CATALOG.write_text(output)


if __name__ == "__main__":
    main()
