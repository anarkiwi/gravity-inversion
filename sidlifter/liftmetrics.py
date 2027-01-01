"""Comparable per-lift quality measures and stage attribution for paired snapshots."""

from collections import Counter

from sidlifter import (
    stagediff,
    stages,
    studyedges,
)

OPTIONAL = frozenset(("overruns", "unmirrored", "unknown_access"))


def measure(path):
    """Sum function measures and count residual lift obligations per translation."""
    snap = stages.Snapshot(path)
    totals = Counter()
    for keys in stagediff.function_keys(stagediff.census(snap)).values():
        totals.update(keys)
    totals["opacity"] = totals["opaque-name"] + 2 * totals["raw-memory"]
    for key in ("traps", "unbounded"):
        totals[key] = len(snap.info[key])
    for key in OPTIONAL.intersection(snap.info):
        totals[key] = (
            int(snap.info[key]) if key == "unknown_access" else len(snap.info[key])
        )
    return dict(totals)


def evidence(a, b):
    """Attribute differences only where both lifts include stage snapshots."""
    if all(
        (path / name).is_file()
        for path in (a, b)
        for name in (stages.STAMP, stages.FACTS)
    ):
        left, right = stages.Snapshot(a), stages.Snapshot(b)
        diff = stagediff.compare(left, right)
        diff["edges"] = studyedges.compare(
            left, right, diff["stages"]["S2"].get("sides", ())
        )
        return diff
    return {}
