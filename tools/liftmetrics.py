"""Comparable per-lift quality measures and stage attribution for paired snapshots."""

from collections import Counter

import stagediff
import stages


def measure(path):
    """Sum function measures and count residual lift obligations per translation."""
    snap = stages.Snapshot(path)
    totals = Counter()
    for keys in stagediff.function_keys(stagediff.census(snap)).values():
        totals.update(keys)
    totals["opacity"] = totals["opaque-name"] + 2 * totals["raw-memory"]
    for key in ("traps", "overruns", "unbounded", "unmirrored"):
        totals[key] = len(snap.info[key])
    totals["unknown_access"] = int(snap.info["unknown_access"])
    return dict(totals)


def evidence(a, b):
    """Attribute differences only where both lifts include stage snapshots."""
    if all(
        (path / name).is_file()
        for path in (a, b)
        for name in (stages.STAMP, stages.FACTS)
    ):
        return stagediff.compare(stages.Snapshot(a), stages.Snapshot(b))
    return {}
