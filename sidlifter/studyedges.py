"""Join frontier changes to trap guards and layout bounds by instruction address."""

from collections import defaultdict

from sidlifter import stages


def bounds(snap):
    """Index table proofs and generated checks by exact access PC."""
    by_pc = defaultdict(list)
    for obj in snap.json(stages.LAYOUT, {}).get("objects", []):
        for table in obj["tables"]:
            for site in table["sites"]:
                by_pc[int(site.split("$")[1], 16)].append(
                    {
                        "site": site,
                        "start": table["start"],
                        "end": table["end"],
                        "stride": table["stride"],
                        "proof": obj["proof"],
                    }
                )
    for check in snap.info.get("overruns", []):
        by_pc[check["pc"]].append(check)
    return by_pc


def guards(snap):
    """Use the branch and destination together, independent of trap renumbering."""
    by_edge = defaultdict(set)
    for number, trap in snap.info.get("trap_info", {}).items():
        for guard in trap["guards"]:
            if guard.get("from") is not None:
                by_edge[guard["from"], guard["at"]].add(int(number))
    return by_edge


def trace(snap, edges):
    """Collect only bounds on a recorded decision chain or a closing overread."""
    syn = snap.pickle(stages.SYNTH_PKL)
    evidence = getattr(syn, "evidence", None)
    records = getattr(evidence, "records", None) or {}
    runs = {r.side: r for r in getattr(syn, "runs", ())}
    limits = bounds(snap)
    traps = guards(snap)
    sides = {
        (b, t): (outcome, reason)
        for b, t, outcome, reason in snap.json(stages.FACTS)["sides"]
    }
    result = {}
    for edge in edges:
        rec = records.get(edge)
        path = getattr(rec, "path", ())
        overreads = getattr(runs.get(edge), "overreads", ())
        pcs = set(path).union(pc for pc, _, _ in overreads)
        result[edge] = {
            "side": sides.get(edge),
            "traps": sorted(traps[edge]),
            "path": path,
            "overreads": overreads,
            "excluded": getattr(rec, "excluded", ()),
            "bounds": [
                {"pc": pc, "limits": limits[pc]} for pc in sorted(pcs & limits.keys())
            ],
        }
    return result


def compare(a, b, changes):
    """Show changed sides and guard presence, even when no side record survives."""
    edges = {tuple(row["side"]) for row in changes}
    edges.update(guards(a).keys() ^ guards(b).keys())
    if not edges:
        return []
    left, right = trace(a, edges), trace(b, edges)
    return [
        {"edge": edge, "before": left[edge], "after": right[edge]}
        for edge in sorted(edges)
    ]
