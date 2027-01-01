"""Explain discovery metrics by cause and list every contributing site."""

import argparse
from collections import defaultdict
from functools import cache
import json
from pathlib import Path
import shlex

from jennings_handler import triage

from sidlifter import stages


def reason(site):
    """Return the measured cause or identify the unclassified evidence."""
    if site["kind"] == "stride":
        return "mixed-indexing" if site["mixed"] else "affine-indexing"
    prefix = "init/" if site.get("init") else ""
    if site["kind"] == "sid-field":
        return prefix + site["field"] + "/" + site["reason"]
    if site["kind"] == "sid-word":
        return prefix + "/".join((site["word"], site["part"], site["reason"]))
    if site.get("pitch"):
        return "frequency/" + site["reason"]
    return site.get(
        "reason",
        {
            "packed-value": "shift-and-or",
            "comparison-arithmetic": "addition-and-comparison",
            "compound-carry-candidate": "linked-overflow-tests",
            "expression": "unclassified",
        }.get(site["kind"], "unclassified"),
    )


def spans(site):
    """Half-open byte ranges of the matched pitch lanes or declared word fields."""
    bases = site.get("bases", ())
    if pitch := site.get("pitch"):
        step = pitch["stride"]
        for base, offset in zip(bases, pitch.get("offsets", ())):
            if base is not None:
                start = base + offset
                stop = start + (pitch["count"] - 1) * step + 1
                if 0 <= start < stop <= 65536:
                    yield start, stop, step
    else:
        for start, last, _ in site.get("type", {}).get("fields", ()):
            if start in bases:
                yield start, last + 1, 1


def range_reader(path):
    """Index the portable facts only when a lift contains a table candidate."""

    @cache
    def evidence():
        return triage.Evidence(json.loads(path.read_text(encoding="utf-8")))

    @cache
    def describe(start, stop, step):
        model = evidence()
        groups = model.access_range(start, stop, step)
        reads = [row for row in groups if not row["store"]]
        seen = {addr for row in reads for addr in row["addresses"]}
        return {
            "start": start,
            "stop": stop,
            "step": step,
            "first_read": start in seen,
            "bytes_read": len(seen),
            "readers": [row["pc"] for row in reads],
            "writers": [row["pc"] for row in groups if row["store"]],
            "origin": triage.strongest(
                model.record(*key)["origin"] for row in reads for key in row["keys"]
            ),
        }

    return describe


def queries(site):
    """Evidence queries on a complete snapshot, retaining lines of input expressions."""
    directory = Path(site["path"]).parent
    keys = [f"line:{line}" for line in sorted({site["line"], *site.get("inputs", ())})]
    if position := site.get("position"):
        keys.append(f"load:{position[0]}:{position[1]}")
    if "load_pcs" in site:
        keys.extend(
            f"load:{line}:{column}"
            for line, column, pcs in zip(
                site["inputs"], site["columns"], site["load_pcs"]
            )
            if pcs
        )
    if any((directory / f).exists() for f in (stages.BECAUSE, stages.FACTS)):
        keys.extend(
            f"addr:{addr:#x}" for addr in sorted(set(site.get("bases", ())) - {None})
        )
    if (directory / stages.FACTS).exists():
        keys.extend(f"range:{a:#x}:{b:#x}:{step}" for a, b, step in spans(site))
    if not (directory / stages.INFO).exists():
        return []
    return [
        shlex.join(["python3", "-m", "sidlifter.why", str(directory), key, "--json"])
        for key in keys
    ]


def owner(site):
    """The stage to inspect, with missing evidence left explicit."""
    code = site.get("reason")
    if code in {
        "no-common-half-tags",
        "ambiguous-low-half",
        "different-word-pair",
        "different-address-sinks",
        "unresolved-sink-pair",
    }:
        return "deity_informant_memory.extents.words"
    if code == "no-shared-record":
        return "deity_informant_memory.records.types"
    if code in {"missing-layout", "missing-origins"}:
        return "missing provenance"
    if code in {
        "one-array",
        "different-index-expressions",
        "layout-word-emitted-as-bytes",
    }:
        return "deity_informant_emitc"
    if (
        site["kind"] in ("compound-carry-candidate", "comparison-arithmetic")
        or code == "high-arithmetic-with-comparison"
    ):
        return "deity_informant.cgen.arithmetic"
    return {
        "semantic-read": "deity_informant_emitc",
        "sid-field": "sidfields._trace",
        "stride": "deity_informant.cgen.portable",
    }.get(site["kind"], "unattributed")


def diagnosis(site):
    """Describe the observed layout or producer without asserting a missed rewrite."""
    if site["kind"] == "semantic-read":
        strength = "Exact load" if site["position"] else "Same address only"
        return f'{strength}. {site["evidence"]}'
    if site["kind"] == "sid-field":
        source = str(site["value"]) if "value" in site else ", ".join(site["sources"])
        return f'{site["field"]} uses {site["bits"]} bit(s) at bit {site["shift"]} from {source}'
    if "pitch" not in site:
        return ""
    pitch = site["pitch"]
    lo, hi = site["arrays"]
    layout = "parallel byte views" if lo != hi else "shared array"
    evidence = (
        f"16-bit frequency from {layout} ({lo} low, {hi} high), "
        f'{pitch["count"]} entries at stride {pitch["stride"]}, '
        f'{pitch["octave_checks"]} octave checks. '
    )
    for view in site.get("ranges", ()):
        first = "read" if view["first_read"] else "no read recorded"
        evidence += (
            f'At ${view["start"]:04X} ({first}), {view["bytes_read"]} distinct bytes '
            f'read in the lane, strongest read evidence {view["origin"]}. '
        )
    return evidence + {
        "ambiguous-low-half": "The low field also has high tags for every shared sink. "
        "Check the use before assigning a global word type.",
        "layout-word-emitted-as-bytes": "Layout pairs these fields. "
        "Check why this consumer uses separate bytes. "
        "Parallel storage can be intentional.",
        "different-index-expressions": "The indices differ in C. "
        "Check their affine forms and ranges.",
        "one-array": "Check the lane offsets and record stride "
        "before treating this as a word array.",
        "different-address-sinks": "Low and high bytes reach distinct address operands.",
        "no-common-half-tags": "Layout lacks a matching low and high sink tag.",
        "no-shared-record": "Layout has no common record for the two fields.",
    }.get(site["reason"], "Check the layout evidence at this use.")


def save(rows, path):
    """Write both complete evidence and a direct query for each partition."""
    path.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    summary = explain(rows)
    for item in summary:
        item["command"] = shlex.join(
            [
                "python3",
                "-m",
                "sidlifter.lifttriage",
                str(path),
                "--metric",
                item["metric"],
                "--reason",
                item["reason"],
            ]
        )
    path.with_suffix(".triage.json").write_text(
        json.dumps(summary, indent=1) + "\n", encoding="utf-8"
    )


def explain(rows, target=None):
    """Partition each raw count by reason, with stable group ids for reduction."""
    groups = defaultdict(list)
    for row in rows:
        for site in row["sites"]:
            if target is None or site["target"] == target:
                groups[site["kind"], reason(site)].append((row["id"], site))
    return [
        {
            "metric": kind,
            "inspect": owner(sites[0][1]),
            "reason": cause,
            "count": len(sites),
            "targets": len({s["target"] for _, s in sites}),
            "distinct_writes": len(
                {
                    (s["target"], s["function"], s["write"])
                    for _, s in sites
                    if "write" in s
                }
            ),
            "groups": sorted({key for key, _ in sites}),
            "example": sites[0][1],
            "example_explanation": diagnosis(sites[0][1]),
            "queries": queries(sites[0][1]),
        }
        for (kind, cause), sites in sorted(
            groups.items(), key=lambda item: (item[0][0], -len(item[1]), item[0][1])
        )
    ]


def _sites(rows, item, target):
    for row in rows:
        if row["id"] in item["groups"]:
            for site in row["sites"]:
                if target in (None, site["target"]) and reason(site) == item["reason"]:
                    yield site


def main(argv=None):
    """Print every cause or drill down to a metric, reason, or individual lift."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("report", type=Path)
    ap.add_argument("--metric")
    ap.add_argument("--reason")
    ap.add_argument("--target")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    rows = json.loads(args.report.read_text(encoding="utf-8"))
    summary = [
        item
        for item in explain(rows, args.target)
        if args.metric in (None, item["metric"])
        and args.reason in (None, item["reason"])
    ]
    if args.json:
        args.json.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    for item in summary:
        site = item["example"]
        print(
            item["metric"],
            item["reason"],
            item["inspect"],
            item["count"],
            "sites",
            item["targets"],
            "lifts",
            f'{site["path"]}:{site["line"]}',
        )
        if args.reason:
            for s in _sites(rows, item, args.target):
                label = f' write #{s["write"]}' if "write" in s else ""
                print(f'  {s["path"]}:{s["line"]} {s["function"]}{label} {s["detail"]}')
                if message := diagnosis(s):
                    print("   ", message)
                for query in queries(s):
                    print("   ", query)
    return 0 if summary else 1


if __name__ == "__main__":
    raise SystemExit(main())
