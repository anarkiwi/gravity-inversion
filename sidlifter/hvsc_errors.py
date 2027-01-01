"""Recheck failed corpus translations and group Clang diagnostics by SARIF rule."""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import subprocess

from tqdm import tqdm

from sidlifter.constructs import ROOT
from sidlifter import stages


def diagnose(path):
    """Return the primary error and its location, keeping crashes distinct."""
    command = [
        os.environ.get("CC", "mos-c64-clang"),
        "-Xclang",
        "-fdiagnostics-format",
        "-Xclang",
        "sarif",
        "-fsyntax-only",
        f"-I{path.parent}",
        f"-I{ROOT / 'sidlifter/c64'}",
        str(path),
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=60
        )
    except subprocess.TimeoutExpired:
        return {"rule": "diagnostic-timeout"}
    if not result.returncode:
        return {"rule": "not-reproduced"}
    try:
        report, _ = json.JSONDecoder().raw_decode(result.stderr.lstrip())
    except ValueError:
        return {"rule": "no-sarif", "message": result.stderr}
    for run in report["runs"]:
        for diagnostic in run["results"]:
            if diagnostic["level"] == "error":
                return {
                    "rule": diagnostic["ruleId"],
                    "message": diagnostic["message"]["text"],
                    "locations": diagnostic.get("locations", []),
                }
    return {"rule": "no-error-record"}


def main(argv=None):
    """Check one completed hvsc_batch directory without changing its status files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    root = parser.parse_args(argv).run
    selected = json.loads((root / "sample.json").read_text(encoding="utf-8"))[
        "selected"
    ]
    keys = [
        key
        for key, row in selected.items()
        if row.get("error") == "CalledProcessError"
        and (root / key / stages.C).is_file()
    ]
    groups = defaultdict(dict)
    for key in tqdm(keys, desc="Clang diagnostics", unit="tune"):
        result = diagnose(root / key / stages.C)
        groups[result.pop("rule")][key] = result
    report = []
    for rule, items in sorted(
        groups.items(), key=lambda pair: (-len(pair[1]), pair[0])
    ):
        players = len({selected[k]["family"] for k in items})
        print(rule, len(items), "lifts", players, "players")
        report.append(
            {
                "rule": rule,
                "targets": len(items),
                "players": players,
                "diagnostics": items,
            }
        )
    (root / "diagnostics.json").write_text(
        json.dumps(report, indent=1) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
