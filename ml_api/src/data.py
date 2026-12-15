"""Acquire and validate the notebook's image-folder release and reviewed OOD sets."""
import os
from pathlib import Path
import re

from .artifacts import digest, read_json
from .labels import overlaps_known_species, read_mappings

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
OOD_SPLITS = {"calibration": "unknown_dev", "test": "unknown_test"}


def resolved_revision(repo, revision, lookup):
    if not re.fullmatch(r"[a-f0-9]{40}", revision or ""):
        revision = lookup(repo, revision=revision).sha
    if not re.fullmatch(r"[a-f0-9]{40}", revision or ""):
        raise ValueError(f"{repo} did not resolve to an immutable commit")
    return revision


def resolve_ood_revision(config):
    if config.energy.ood_repository:
        from huggingface_hub import HfApi

        energy = config.energy
        energy.ood_revision = resolved_revision(energy.ood_repository, energy.ood_revision, HfApi().dataset_info)


def resolve_revisions(config):
    from huggingface_hub import HfApi

    api = HfApi()
    for entry, repo, lookup in (
        (config.dataset, config.dataset.repository, api.dataset_info),
        (config.model, config.model.pretrained_id, api.model_info),
    ):
        entry.revision = resolved_revision(repo, entry.revision, lookup)
    resolve_ood_revision(config)


def acquire(config):
    from huggingface_hub import snapshot_download

    dataset = config.dataset
    patterns = [f"{folder}/*/*.jpg" for folder in dataset.splits.values()]
    return Path(snapshot_download(dataset.repository, repo_type="dataset", revision=dataset.revision,
                                  allow_patterns=[*patterns, "labels.csv", "class_to_idx.json"], max_workers=16))


def ood_directories(config):
    energy = config.energy
    if not energy.ood_repository:
        return {"calibration": Path(energy.calibration_dir).expanduser(),
                "test": Path(energy.test_dir).expanduser()}

    from huggingface_hub import snapshot_download

    if not re.fullmatch(r"[a-f0-9]{40}", energy.ood_revision or ""):
        raise ValueError("Resolve the Hugging Face OOD dataset to a commit before downloading")
    snapshot = Path(snapshot_download(
        energy.ood_repository, repo_type="dataset", revision=energy.ood_revision,
        allow_patterns=[f"{folder}/*/*" for folder in OOD_SPLITS.values()],
    ))
    return {name: snapshot / folder for name, folder in OOD_SPLITS.items()}


def known_rows(config, snapshot):
    folders, export_ids = read_mappings(snapshot / "labels.csv", snapshot / "class_to_idx.json",
                                       config.model.num_classes)
    order = sorted(folders)
    splits = {}
    for (name, folder), expected in zip(config.dataset.splits.items(), config.dataset.expected_counts):
        directory = snapshot / folder
        actual = {p.parent.name for p in directory.glob("*/*.jpg")}
        if actual != set(order):
            raise ValueError(f"{name} split class folders disagree with labels.csv")
        rows = [(path, index) for index, key in enumerate(order)
                for path in sorted((directory / key).glob("*.jpg"))]
        if len(rows) != expected:
            raise ValueError(f"{name} split has {len(rows)} images, expected {expected}")
        splits[name] = rows
    return splits, [folders[key] for key in order], export_ids


def unknown_rows(directory, classes):
    directory = Path(directory)
    paths = sorted(path for path in directory.rglob("*") if path.suffix.lower() in EXTENSIONS and path.is_file())
    if not paths:
        raise ValueError(f"No reviewed OOD images in {directory}. Expected <species>/<image> files.")
    if any(len(path.relative_to(directory).parts) != 2 for path in paths):
        raise ValueError(f"Expected species/image files under {directory}")
    species = {path.parent.name for path in paths}
    if any(overlaps_known_species(name, classes) for name in species):
        raise ValueError(f"OOD species overlap with known classes in {directory}")
    return paths, {name.replace("-", " ").replace("_", " ").casefold() for name in species}


def fingerprint(paths, root, *, decode=True):
    from PIL import Image

    results = {}
    for path in paths:
        if decode:
            with Image.open(path) as image:
                image.load()
        results[path.relative_to(root).as_posix()] = digest(path)
    return results


def validate_known(config, snapshot):
    splits, classes, export_ids = known_rows(config, snapshot)
    hashes = {name: fingerprint((path for path, _ in rows), snapshot) for name, rows in splits.items()}
    distinct(hashes)
    return splits, {"classes": classes, "export_class_to_idx": export_ids, "known": hashes}


def distinct(groups):
    seen = set()
    for name, hashes in groups.items():
        values = set(hashes.values())
        if seen & values:
            raise ValueError(f"Image content appears in multiple dataset splits ({name})")
        seen.update(values)


def validate_sets(config, snapshot):
    _, metadata = validate_known(config, snapshot)
    groups, species = {}, {}
    for name, directory in ood_directories(config).items():
        paths, species[name] = unknown_rows(directory, metadata["classes"])
        groups[name] = fingerprint(paths, directory)
    if species["calibration"] & species["test"]:
        raise ValueError("OOD calibration and test species must be disjoint")
    distinct({**metadata["known"], **{f"ood_{name}": hashes for name, hashes in groups.items()}})
    return {**metadata, "ood": groups}


def checked_known(config, root, snapshot, split):
    rows, classes, _ = known_rows(config, snapshot)
    metadata = read_json(root / "data/validated.json")
    if classes != metadata["classes"] or fingerprint((path for path, _ in rows[split]), snapshot, decode=False) != metadata["known"][split]:
        raise ValueError(f"Validated ID {split} split has changed")
    return rows[split], classes


def checked_unknown(config, root, split):
    directory = ood_directories(config)[split]
    metadata = read_json(root / "data/validated.json")
    paths, _ = unknown_rows(directory, metadata["classes"])
    if fingerprint(paths, directory, decode=False) != metadata["ood"][split]:
        raise ValueError(f"Validated OOD {split} split has changed")
    return [(path, -1) for path in paths]
