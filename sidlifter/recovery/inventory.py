# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Inventory cursor updates with their typed access and control evidence."""

from collections import defaultdict

from c_clearly.cursors import CursorIndex, source_text

from sidlifter.recovery import localcursors
from sidlifter.recovery.cross import call_effects
from sidlifter.recovery.cursorflow import forwarded, snapshots
from sidlifter.recovery.machines import analyze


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
    """List update sites by line and cell."""
    helpers = {f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions}
    effects = call_effects(helpers)
    report = analyze(unit, entry=entry, helpers=helpers, effects=effects)
    rows = [
        *localcursors.detect(unit, helpers=helpers),
        *forwarded(helpers, effects),
        *_indexed(helpers, report),
    ]
    return sorted(rows, key=lambda row: (row["line"], row["cell"]))
