"""Resolve the pinned GoatTracker 2 release for Make and the packer."""

import os
from pathlib import Path

from fixturecache import Cache, Manifest

ROOT = Path(__file__).resolve().parents[1]


def release():
    """Return the verified archive, accepting an existing named copy."""
    entry = Manifest.load(ROOT / "fixtures.toml")["gt2"]
    cache = Cache(
        os.getenv("FIXTURECACHE_DIR", ROOT / ".fixturecache"),
        intervals={"csdb.dk": 0.5},
    )
    legacy = ROOT / "fixtures" / entry.filename
    if legacy.is_file() and cache.get(entry.sha256) is None:
        try:
            return cache.put_file(legacy, expected_sha256=entry.sha256)
        except ValueError:
            pass
    return cache.resolve(entry)


if __name__ == "__main__":
    print(release())
