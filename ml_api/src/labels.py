"""Canonical labels shared by the Hub loader and the pipeline."""

import csv
import json
from pathlib import Path
import re


def read_mappings(labels_path, mapping_path, class_count):
    with Path(labels_path).open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    folders = {row["folder_name"]: row["export_label"] for row in rows}
    export_ids = {row["export_label"]: int(row["label_index"]) for row in rows}
    if len(rows) != class_count or len(folders) != class_count or len(export_ids) != class_count:
        raise ValueError(f"Dataset must contain {class_count} distinct classes")
    if export_ids != json.loads(Path(mapping_path).read_text(encoding="utf-8")):
        raise ValueError("labels.csv and class_to_idx.json disagree")
    return folders, export_ids


def _label_key(name):
    return " ".join(re.sub(r"^\d+_", "", name).casefold().replace("-", " ").replace("_", " ").split())


def overlaps_known_species(species, classes):
    key = _label_key(species)
    return any(key == known or key.startswith(known + " ") or known.startswith(key + " ")
               for known in map(_label_key, classes))
