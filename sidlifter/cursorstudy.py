"""Recover function-local cursor transitions from a frozen lift study."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from tqdm import tqdm
from c_clearly.census import Unit
from c_clearly.cursors import CursorIndex, indexed, source_text

from sidlifter import accessors


def recover(graph):
    """Group witnesses by storage identity and account for other direct writes."""
    index = CursorIndex(graph)
    groups = {}
    for step in indexed(index):
        groups.setdefault(index.cell(step.cell), []).append(step)

    def site(vertex):
        return {"vertex": vertex, "line": graph.unit.line(graph.cfg.nodes[vertex])}

    for key, steps in groups.items():
        covered = set()
        transitions = []
        for step in steps:
            covered.add(step.advance)
            covered.update(r.reset for r in step.retries)
            transitions.append(
                {
                    "load": site(step.load),
                    "lookup": site(step.lookup),
                    "access": source_text(graph.unit, step.access),
                    "advance": site(step.advance),
                    "stride": step.stride,
                    "holds": [
                        {"guard": site(h.guard), "sentinel": h.sentinel}
                        for h in step.holds
                    ],
                    "retries": [
                        {
                            "guard": site(r.guard),
                            "sentinel": r.sentinel,
                            "reset": site(r.reset),
                            "restart": r.restart,
                        }
                        for r in step.retries
                    ],
                }
            )
        yield {
            "function": graph.fd.decl.name,
            "cell": source_text(graph.unit, steps[0].cell),
            "transitions": transitions,
            "other_writes": [site(v) for v in sorted(index.writes[key] - covered)],
        }


def sample(root):
    """Read the frozen selection, including cases without findings."""
    return json.loads((root / "sample.json").read_text())["selected"]


def study(dev, test):
    """Reject leakage before parsing any lift."""
    reference, selected = sample(dev), sample(test)
    families = {row["family"] for row in reference.values()}
    if reference.keys() & selected.keys() or any(
        row["family"] in families for row in selected.values()
    ):
        raise ValueError("overlapping tune or family")
    results = {}
    for case, row in tqdm(sorted(selected.items()), unit="lift"):
        source = test / case / "lift.c"
        with TemporaryDirectory() as tmp:
            info = accessors.beside(source)
            unit = Unit(accessors.copy_bytes(source, tmp, info), args=["-Ic64"])
            results[case] = {
                "family": row["family"],
                "cursors": [
                    cursor for fn in unit.functions for cursor in recover(unit.flow(fn))
                ],
            }
    return results


def main():
    """Write a JSON report to stdout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("heldout", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.development, args.heldout), indent=2))


if __name__ == "__main__":
    main()
