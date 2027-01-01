"""Reusable reference coverage for exactly one ordered PSID run."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from deity_informant_evidence.coverage import CoverageMap
from jennings_handler import playcoverage


def coverage(data, frames, song=None, jobs=1, init=False):
    """Load a fresh map per caller from a cache scoped to the emulator environment."""
    directory = os.getenv("GI_FOOTPRINT_CACHE")
    if not directory:
        return playcoverage.coverage(data, frames, song, jobs, init=init)
    key = hashlib.sha256(data)
    key.update(json.dumps([frames, song]).encode())
    path = Path(directory) / ("" if init else "play") / f"{key.hexdigest()}.npz"
    if path.is_file():
        return CoverageMap.load(path)
    result = playcoverage.coverage(data, frames, song, jobs, init=init)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        result.save(staged)
        staged.replace(path)
    return result
