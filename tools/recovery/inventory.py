# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Inventory cursor updates with their typed access and control evidence."""

from collections import defaultdict

from wayward_eagle.cursors import CursorIndex, source_text

from recovery import localcursors, wordcursors
from recovery.cross import call_effects
from recovery.cursorflow import forwarded, snapshots
from recovery.machines import analyze


def _indexed(helpers, report):
    machines = {(m["function"], m["vertex"]): m for m in report["machines"]}
    contexts = defaultdict(list)
    for path in report["persistent"]:
        contexts[path["function"], path["vertex"]].append(path)
    for name, index in helpers.items():
        hits = {}
        for step, _, _, lookup in snapshots(index):
            hits.setdefault(step, set()).add(
                index.unit.line(index.graph.cfg.nodes[lookup])
            )
        for i, cell, _, _, stride in index.steps:
            if (name, i) not in machines and i not in hits:
                continue
            machine = machines.get((name, i))
            yield {
                "function": name,
                "cell": source_text(index.unit, cell),
                "line": index.unit.line(index.graph.cfg.nodes[i]),
                "stride": stride,
                "kind": "indexed" if machine else "snapshot",
                "evidence": machine or {"reads": sorted(hits[i])},
                "contexts": contexts[name, i],
            }


def inventory(unit, entry="play"):
    """List update sites, preferring a word witness over its low-byte projection."""
    helpers = {f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions}
    effects = call_effects(helpers)
    report = analyze(unit, entry=entry, helpers=helpers, effects=effects)
    words = [
        dict(row, kind="word")
        for row in wordcursors.detect(unit, report=report, helpers=helpers)
    ]
    projected = {(r["function"], r["line"], r["cell"]) for r in words}
    rows = (
        words
        + list(localcursors.detect(unit, helpers=helpers))
        + list(forwarded(helpers, effects))
    )
    rows.extend(
        r
        for r in _indexed(helpers, report)
        if (r["function"], r["line"], r["cell"]) not in projected
    )
    return sorted(rows, key=lambda row: (row["line"], row["cell"]))
