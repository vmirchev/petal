"""Extract conservative cat-toxicity findings from two reusable sources.

This is intentionally source-specific. If the source structure or the expected
wording changes, extraction fails instead of silently creating new safety claims.
Only explicit risks are recorded; absence from either source means unknown.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen


FDA_URL = "https://www.fda.gov/animal-veterinary/animal-health-literacy/lovely-lilies-and-curious-cats-dangerous-combination"
REVIEW_URL = "https://www.frontiersin.org/journals/veterinary-science/articles/10.3389/fvets.2020.00487/full"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MAPPING = ROOT / "ml_api/models/siglip2-base-vhf-frozen-head-bs32-s42_20261208-151931/class_mapping.json"
DEFAULT_OUTPUT = ROOT / "toxicity/findings.json"


class SourceFormatError(ValueError):
    """Raised when a source no longer supports a known extraction rule."""


@dataclass
class Element:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Element | str] = field(default_factory=list)

    def text(self) -> str:
        return normalize("".join(child.text() if isinstance(child, Element) else child for child in self.children))

    def descendants(self, tag: str | None = None):
        for child in self.children:
            if isinstance(child, Element):
                if tag is None or child.tag == tag:
                    yield child
                yield from child.descendants(tag)


def normalize(value: str) -> str:
    return " ".join(value.split())


class DocumentParser(HTMLParser):
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.stack = [self.root]
        self.ignored: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.ignored is not None:
            return
        if tag in {"script", "style", "noscript"}:
            self.ignored = tag
            return
        element = Element(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(element)
        if tag not in self.VOID_TAGS:
            self.stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.ignored is not None:
            if tag == self.ignored:
                self.ignored = None
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if self.ignored is None:
            self.stack[-1].children.append(data)


def document(html: str) -> Element:
    parser = DocumentParser()
    parser.feed(html)
    parser.close()
    return parser.root


def find_one(root: Element, tag: str, **attrs: str) -> Element | None:
    return next((element for element in root.descendants(tag)
                 if all(element.attrs.get(key) == value for key, value in attrs.items())), None)


def finding(source: str, url: str, section: str, summary: str, risk: str) -> dict[str, str]:
    return {"source": source, "url": url, "section": section, "finding": risk, "summary": summary}


def parse_fda(html: str) -> tuple[str, dict[str, list[dict[str, str]]]]:
    root = document(html)
    article = find_one(root, "article", id="main-content")
    table = next((item for item in root.descendants("table")
                  if item.attrs.get("summary") == "Most Dangerous Lilies for Cats"), None)
    if article is None or table is None or not any(
        heading.text() == "Highly Toxic Lilies for Cats" for heading in article.descendants("h2")
    ):
        raise SourceFormatError("FDA high-toxicity table or heading was not found")

    table_names = []
    for row in table.descendants("tr"):
        cells = list(row.descendants("td"))
        if len(cells) >= 2:
            table_names.append(cells[1].text().casefold())
    if "hemerocallis species" not in table_names:
        raise SourceFormatError("FDA no longer lists Hemerocallis species in its high-toxicity table")

    content_date = next((item.attrs.get("datetime", "")[:10] for item in root.descendants("time")
                         if re.fullmatch(r"\d{4}-\d{2}-\d{2}", item.attrs.get("datetime", "")[:10])), None)
    if content_date is None:
        raise SourceFormatError("FDA content date was not found")
    return content_date, {
        "hemerocallis": [finding(
            "fda_lilies", FDA_URL, "Highly Toxic Lilies for Cats",
            "Daylilies are listed among lilies highly toxic to cats, with a risk of kidney failure.",
            "high_toxicity_risk",
        )]
    }


# Each rule requires source wording that supports the stated finding. Changes to
# a section cause an explicit failure, which calls for manual review.
REVIEW_RULES = {
    "cyclamen": {
        "heading": "Cyclamen Spp.",
        "required": ("toxic terpenoid saponins", "ingestion of this plant"),
        "summary": "The review reports toxic saponins and illness after ingestion.",
        "risk": "known_toxicity_risk",
    },
    "dieffenbachia": {
        "heading": "Dieffenbachia Spp.",
        "required": ("ingestion of stems or leaves", "cats are particularly sensitive"),
        "summary": "The review reports oral inflammation after ingestion and notes cat sensitivity.",
        "risk": "known_toxicity_risk",
    },
    "euphorbia pulcherrima": {
        "heading": "Euphorbia Pulcherrima",
        "required": ("milky latex", "strong irritant"),
        "summary": "The review identifies poinsettia latex as an irritant.",
        "risk": "irritant_risk",
    },
    "spathiphyllum": {
        "heading": "Spathiphyllum Spp.",
        "required": ("if ingested", "oral irritation"),
        "summary": "The review reports oral irritation and vomiting after ingestion.",
        "risk": "oral_irritant_risk",
    },
}


def parse_review(html: str) -> tuple[str, dict[str, list[dict[str, str]]]]:
    root = document(html)
    publication = find_one(root, "meta", name="citation_publication_date")
    doi = find_one(root, "meta", name="citation_doi")
    if publication is None or doi is None or doi.attrs.get("content") != "10.3389/fvets.2020.00487":
        raise SourceFormatError("Unexpected review metadata")
    try:
        publication_date = datetime.strptime(publication.attrs["content"], "%Y/%m/%d").date().isoformat()
    except (KeyError, ValueError) as error:
        raise SourceFormatError("Unexpected review publication date") from error

    sections = {}
    for element in root.descendants("div"):
        section_id = element.attrs.get("id", "")
        if re.fullmatch(r"s\d+", section_id):
            heading = next(element.descendants("h2"), None)
            if heading is not None:
                sections[heading.text().casefold()] = (section_id, element.text().casefold())
    if len(sections) < 10:
        raise SourceFormatError("Review sections were not found")

    results: dict[str, list[dict[str, str]]] = {}
    for plant, rule in REVIEW_RULES.items():
        match = sections.get(rule["heading"].casefold())
        if match is None or not all(term in match[1] for term in rule["required"]):
            raise SourceFormatError(f"Review no longer supports the {plant} extraction rule")
        section_id, _ = match
        results[plant] = [finding(
            "frontiers_review", REVIEW_URL + "#" + section_id,
            rule["heading"], rule["summary"], rule["risk"],
        )]
    return publication_date, results


def build_catalog(mapping: dict, fda_html: str, review_html: str, review_date: str) -> dict:
    classes = mapping.get("index_to_class")
    if isinstance(classes, dict):
        classes = [classes[str(index)] for index in range(len(classes))]
    if not isinstance(classes, list) or not all(isinstance(name, str) for name in classes):
        raise ValueError("class mapping must contain index_to_class")
    fda_date, fda_findings = parse_fda(fda_html)
    article_date, article_findings = parse_review(review_html)
    plants = []
    for class_index, class_name in enumerate(classes):
        evidence = fda_findings.get(class_name.casefold(), []) + article_findings.get(class_name.casefold(), [])
        plants.append({
            "class_index": class_index,
            "class_name": class_name,
            "toxicity_finding": "known_risk" if evidence else "unknown",
            "evidence": evidence,
            "review_date": review_date,
            "review_method": "automated_source_check",
            "human_review_date": None,
        })
    return {
        "schema_version": 1,
        "class_mapping_sha256": hashlib.sha256(
            json.dumps(classes, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "sources": {
            "fda_lilies": {
                "url": FDA_URL,
                "source_date": fda_date,
                "reuse": "FDA public domain, unless otherwise noted",
                "reuse_policy_url": "https://www.fda.gov/about-fda/about-website/website-policies",
            },
            "frontiers_review": {
                "url": REVIEW_URL,
                "source_date": article_date,
                "reuse": "CC BY 4.0; cite Bertero, Fossati and Caloni (2020), DOI 10.3389/fvets.2020.00487",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            },
        },
        "plants": plants,
    }


def retain_manual_entries(catalog: dict, previous: dict) -> dict:
    """Keep evidence attached to its exact label as the class list changes."""
    old_by_name = {plant.get("class_name"): plant for plant in previous.get("plants", [])
                   if isinstance(plant, dict)}
    for plant in catalog["plants"]:
        old = old_by_name.get(plant["class_name"])
        if not old or old.get("review_method") != "manual_entry":
            continue
        if old.get("toxicity_finding") not in {"unknown", "known_risk", "reported_non_toxic"}:
            continue
        if not isinstance(old.get("evidence"), list) or not isinstance(old.get("review_date"), str):
            continue
        for key in ("toxicity_finding", "evidence", "review_date", "review_method"):
            plant[key] = old[key]
        plant["human_review_date"] = old.get("human_review_date")
        for item in plant["evidence"]:
            source = item["source"]
            if source in previous.get("sources", {}):
                catalog["sources"].setdefault(source, previous["sources"][source])
    return catalog


def fetch(url: str) -> str:
    request = Request(url, headers={"User-Agent": "cat-safe-flower-classifier/1.0 (source review)"})
    with urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fda-html", type=Path, help="Use an already downloaded FDA page")
    parser.add_argument("--review-html", type=Path, help="Use an already downloaded Frontiers review")
    parser.add_argument("--class-mapping", type=Path, default=DEFAULT_MAPPING)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    fda_html = args.fda_html.read_text(encoding="utf-8") if args.fda_html else fetch(FDA_URL)
    review_html = args.review_html.read_text(encoding="utf-8") if args.review_html else fetch(REVIEW_URL)
    mapping = json.loads(args.class_mapping.read_text(encoding="utf-8"))
    today = datetime.now(timezone.utc).date().isoformat()
    catalog = build_catalog(mapping, fda_html, review_html, today)
    if args.output.is_file():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        catalog = retain_manual_entries(catalog, previous)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    known = sum(plant["toxicity_finding"] == "known_risk" for plant in catalog["plants"])
    print(f"Saved {len(catalog['plants'])} plants to {args.output} ({known} with sourced risks; remainder unknown)")


if __name__ == "__main__":
    main()
