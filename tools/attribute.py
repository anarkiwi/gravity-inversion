"""Group wayward-eagle graph contributions across an archived lift sample."""

import argparse
from collections import Counter, defaultdict
from multiprocessing import get_context
from pathlib import Path
import json
import sys

from tqdm import tqdm
from wayward_eagle.attribution import charges, graph
from wayward_eagle.census import Unit

import accessors

C64 = Path(__file__).resolve().parents[1] / "c64"


def parse(path):
    """Use the lift headers and the project's C64 support headers, as the census counts them."""
    with accessors.counted([path]) as (copy,):
        return Unit(copy, args=[f"-I{path.parent}", f"-I{C64}"])


def measure(job):
    """Accumulate a tune locally, retaining a reproducible example per motif."""
    path, family = job
    unit = parse(path)
    counts, examples = defaultdict(Counter), {}
    for function in unit.functions:
        flow = unit.flow(function)
        for event in charges(flow):
            key = event.metric, event.reason, event.motif
            row = counts[key]
            row["sites"] += 1
            row["cost"] += event.cost
            row["copies"] += int(event.replaceable)
            if key not in examples:
                loc = unit.c.sema[event.node].begin
                examples[key] = (
                    path.parent.name,
                    function.decl.name,
                    loc.line,
                    loc.col,
                )
    return family, dict(counts), examples


def frontier(rows):
    """Maximise cost, sites, family breadth and verified copy candidates per metric."""
    best = set()
    for row in sorted(rows, key=coordinates, reverse=True):
        point = coordinates(row)
        if not any(p != point and all(a >= b for a, b in zip(p, point)) for p in best):
            best.add(point)
            row["frontier"] = True
        else:
            row["frontier"] = False


def coordinates(row):
    """Independent dimensions within a metric."""
    return row["cost"], row["sites"], row["families"], row["copies"]


def report(results):
    """Merge per-tune results independently of worker completion order."""
    totals, families, examples = defaultdict(Counter), defaultdict(set), {}
    for family, counts, sites in results:
        for key, values in counts.items():
            totals[key].update(values)
            totals[key]["tunes"] += 1
            if family and family != "*Unidentified*":
                families[key].add(family)
            examples[key] = min(examples.get(key, sites[key]), sites[key])
    metrics = defaultdict(list)
    for key in sorted(totals):
        metric, reason, motif = key
        metrics[metric].append(
            dict(
                totals[key],
                reason=reason,
                motif=motif,
                families=len(families[key]),
                example=examples[key],
            )
        )
    for rows in metrics.values():
        frontier(rows)
        rows.sort(key=coordinates, reverse=True)
    return dict(metrics)


def attempt(job):
    """Identify failed parses without losing the rest of the sample."""
    try:
        return measure(job)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return job[0].parent.name, f"{type(exc).__name__}: {exc}"


def successes(results, failures):
    """Partition failures from complete tune results."""
    for result in results:
        if len(result) == 2:
            failures[result[0]] = result[1]
        else:
            yield result


def main():
    """Read successful sample entries and write the graph census as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("-j", type=int, default=1)
    parser.add_argument("--mode", choices=("play", "interrupt"))
    parser.add_argument(
        "--graph",
        nargs=2,
        metavar=("DIGEST", "FUNCTION"),
        help="export a single example's syntax and flow graphs",
    )
    args = parser.parse_args()
    sample = json.loads((args.run / "sample.json").read_text())["selected"]
    depth = max(sys.getrecursionlimit(), 10000)
    if args.graph:
        key, name = args.graph
        if key not in sample or "failure" in sample[key]:
            parser.error("expected a successful lift digest")
        sys.setrecursionlimit(depth)
        unit = parse(args.run / key / "lift.c")
        for function in unit.functions:
            if function.decl.name == name:
                data = graph(unit.flow(function))
                args.output.write_text(json.dumps(data, indent=2) + "\n")
                return
        parser.error(f"unknown function {name}")
    jobs = [
        (args.run / key / "lift.c", row["family"])
        for key, row in sample.items()
        if "failure" not in row
        and (args.mode is None or row["interrupt"] == (args.mode == "interrupt"))
    ]
    failures = {}
    with get_context("forkserver").Pool(
        args.j, initializer=sys.setrecursionlimit, initargs=(depth,)
    ) as pool:
        results = pool.imap_unordered(attempt, jobs)
        data = report(
            successes(
                tqdm(results, total=len(jobs), unit="lift", desc="Attribute"), failures
            )
        )
    args.output.write_text(
        json.dumps(
            {
                "lifts": len(jobs) - len(failures),
                "failures": dict(sorted(failures.items())),
                "metrics": data,
            },
            indent=2,
        )
        + "\n"
    )

    if failures:
        raise SystemExit(f"{len(failures)} incomplete lifts, see {args.output}")


if __name__ == "__main__":
    main()
