"""Freeze a cohort of exact baseline replays from a completed discovery run."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path

from tqdm import tqdm

from sidlifter import (
    liftstudy,
    studyreplay,
)


def screen(source, root, data, jobs):
    """Replay each successful lift over its requested call count."""
    selected = data["selected"]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        tasks = {
            pool.submit(
                studyreplay.replay, source / key, root / row["path"], data["calls"]
            ): key
            for key, row in selected.items()
            if "failure" not in row
        }
        for task in tqdm(
            as_completed(tasks), total=len(tasks), desc="replay", unit="sid"
        ):
            selected[tasks[task]]["replay"] = task.result()


def save(path, data):
    """Write a discovery artifact."""
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def main(argv=None):
    """Keep the full screening record and index only the matching artifacts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="trusted discovery directory")
    parser.add_argument("root", type=Path, help="HVSC root")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args(argv)
    data = liftstudy.manifest(args.source)
    if not isinstance(data["calls"], int) or data["calls"] <= 0 or args.jobs <= 0:
        parser.error("require discovery with positive --calls and positive workers")
    args.out.mkdir(parents=True)
    screen(args.source, args.root, data, args.jobs)
    save(args.out / "screen.json", data)
    files = {}
    omitted = Counter()
    for key, row in data["selected"].items():
        status = row.pop("replay", {}).get("status", "unlifted")
        if status != "ok":
            omitted[status] += 1
            continue
        files[key] = row
        (args.out / key).symlink_to(os.path.relpath(args.source / key, args.out))
    save(args.out / "catalog.json", {"files": files, "omitted": omitted})
    represented = Counter(row["family"] for row in files.values())
    print(len(files), "exact replays", len(represented), "families", dict(omitted))
    if not files:
        return 1
    data.update(
        selected=files,
        represented=represented,
        lifted=len(files),
        eligible=len(files),
        omitted=omitted,
    )
    save(args.out / "sample.json", data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
