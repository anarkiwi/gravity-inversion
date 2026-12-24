"""Recover a frozen lift cohort and compare C readability and compiler outputs."""

import argparse
from collections import Counter
import json
from pathlib import Path

from tqdm import tqdm
from wayward_eagle.census import COGNITIVE, census

from recovery.objects import C64, object_bytes
from recovery.pipeline import recover


def metrics(path):
    """Count function-level sites and total per-function costs."""
    report = census(path, [path.parent, C64])
    totals = Counter(
        {
            key: sum(getattr(report, key).values())
            for key in ("complexity", "locals", "lines", "statements")
        }
    )
    totals.update(
        site.cls for site in report.sites if site.function and site.cls != COGNITIVE
    )
    totals["opacity"] = totals["opaque-name"] + 2 * totals["raw-memory"]
    return totals


def compare(path, output):
    """Run the same verified recovery for each original translation unit."""
    source, header, stats = recover(path, verify_views=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(source, encoding="utf8")
    output.with_suffix(".h").write_text(header, encoding="utf8")
    changed = any(
        path.with_suffix(s).read_bytes() != output.with_suffix(s).read_bytes()
        for s in (".c", ".h")
    )
    before = metrics(path)
    return {
        "stats": stats,
        "changed": changed,
        "before": before,
        "after": metrics(output) if changed else before,
        "host": object_bytes(path, False) == object_bytes(output, False),
        "mos": object_bytes(path, True) == object_bytes(output, True),
    }


def run(root, dest):
    """Process each selected lift, including controls with unchanged source."""
    selected = json.loads((root / "sample.json").read_bytes())["selected"]
    if dest.resolve() == root.resolve():
        raise ValueError("Use a separate output directory")
    dest.mkdir(parents=True, exist_ok=True)
    rows = {}
    for key, meta in tqdm(sorted(selected.items()), unit="lift"):
        if not key or key in (".", "..") or Path(key).name != key:
            raise ValueError(f"Invalid case name {key!r}")
        row = compare(root / key / "lift.c", dest / key / "lift.c")
        rows[key] = {"family": meta.get("family"), **row}
    (dest / "results.json").write_text(
        json.dumps(rows, indent=2) + "\n", encoding="utf8"
    )
    print(len(rows), "lifts,", sum(row["changed"] for row in rows.values()), "changed")
    for compiler in ("host", "mos"):
        changed = [key for key, row in rows.items() if not row[compiler]]
        print(compiler, len(changed), "different objects", *changed)
    for metric in ("opacity", "complexity", "locals", "lines", "statements"):
        print(
            metric,
            *(
                sum(row[arm][metric] for row in rows.values())
                for arm in ("before", "after")
            ),
        )
    return rows


def main():
    """Parse cohort and output directories."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input",
        type=Path,
        help="Directory containing sample.json and one directory per case",
    )
    parser.add_argument(
        "output", type=Path, help="Directory for lift pairs and results.json"
    )
    args = parser.parse_args()
    run(args.input, args.output)


if __name__ == "__main__":
    main()
