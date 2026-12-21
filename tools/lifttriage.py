"""Explain discovery metrics by cause and list every contributing site."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import shlex

import stages


def reason(site):
    """Return the measured cause or identify the unclassified evidence."""
    if site["kind"] == "stride":
        return "mixed-indexing" if site["mixed"] else "affine-indexing"
    if site["kind"] == "sid-word":
        return "/".join((site["word"], site["part"], site["reason"]))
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


def queries(site):
    """Evidence queries on a complete snapshot, retaining lines of input expressions."""
    directory = Path(site["path"]).parent
    keys = [f"line:{line}" for line in sorted({site["line"], *site.get("inputs", ())})]
    if (directory / stages.BECAUSE).exists():
        keys.extend(
            f"addr:{addr:#x}" for addr in sorted(set(site.get("bases", ())) - {None})
        )
    if not (directory / stages.INFO).exists():
        return []
    return [
        shlex.join(["python3", "tools/why.py", str(directory), key, "--json"])
        for key in keys
    ]


def owner(site):
    """The stage to inspect, with missing evidence left explicit."""
    code = site.get("reason")
    if code in {
        "no-common-half-tags",
        "ambiguous-low-half",
        "different-word-pair",
        "unresolved-sink-pair",
    }:
        return "darc_cyty.extents.words"
    if code == "no-shared-record":
        return "darc_cyty.extents._types"
    if code in {"missing-layout", "missing-origins"}:
        return "missing provenance"
    if code in {
        "one-array",
        "different-index-expressions",
        "layout-word-emitted-as-bytes",
    }:
        return "deity_informant.cgen.printer"
    if (
        site["kind"] in ("compound-carry-candidate", "comparison-arithmetic")
        or code == "high-arithmetic-with-comparison"
    ):
        return "deity_informant.cgen.arithmetic"
    return (
        "deity_informant.cgen.indices" if site["kind"] == "stride" else "unattributed"
    )


def save(rows, path):
    """Write both complete evidence and a direct query for each partition."""
    path.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    summary = explain(rows)
    for item in summary:
        item["command"] = shlex.join(
            [
                "python3",
                "tools/lifttriage.py",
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
            "groups": sorted({key for key, _ in sites}),
            "example": sites[0][1],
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
                print(f'  {s["path"]}:{s["line"]} {s["function"]} {s["detail"]}')
                if pitch := s.get("pitch"):
                    print("   ", s["word"], s["bits"], "bits", pitch)
                for query in queries(s):
                    print("   ", query)
    return 0 if summary else 1


if __name__ == "__main__":
    raise SystemExit(main())
