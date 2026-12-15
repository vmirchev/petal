"""Runtime settings read from environment variables."""

from __future__ import annotations

import json
import os
from pathlib import Path


DEFAULT_MODEL_DIR = Path(__file__).resolve().parents[1] / "models" / "siglip2-base-vhf-frozen-head-bs32-s42_20261208-151931"


def model_dir() -> Path:
    """Return the deployment bundle directory, optionally overridden at runtime."""
    directory = Path(os.environ.get("MODEL_DIR", str(DEFAULT_MODEL_DIR))).expanduser()
    pointer = directory / "deployment.json"
    if pointer.is_file():
        release = json.loads(pointer.read_text(encoding="utf-8"))["current"]
        if not valid_release_id(release):
            raise ValueError("Invalid current model release identifier")
        return directory / "releases" / release
    return directory


def valid_release_id(value):
    import re
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", value) is not None
