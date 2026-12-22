"""Compare a sequence of shadow lifters on a frozen player sample."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path

from tqdm import tqdm

import discovery
import liftmetrics
import lifttriage
import stages
import why


def inspect(path):
    """Rescore one artifact under the study's common evaluator."""
    rows = discovery.group([path / stages.C])
    groups = lifttriage.explain(rows)
    snap = stages.Snapshot(path)
    scope = snap.info.get("scope") or snap.json(stages.FACTS, {}).get("scope") or {}
    examples = {f"{g['metric']}/{g['reason']}": g for g in groups}
    return {
        "scope": [scope.get("mode"), scope.get("calls")],
        "metrics": liftmetrics.measure(path),
        "sites": {key: g["count"] for key, g in examples.items()},
        "examples": examples,
    }


def read(path):
    """Load an experiment artifact."""
    return json.loads(path.read_text(encoding="utf-8"))


def manifest(root):
    """Reject plans and interrupted campaigns before pairing."""
    data = read(root / "sample.json")
    selected = data["selected"]
    if not selected or data.get("lifted") != sum(
        "failure" not in row for row in selected.values()
    ):
        raise ValueError(f"{root}: incomplete sample")
    return data


def design(data):
    """Freeze content, family assignment, player profile and requested scope."""
    return (
        data["scope"],
        data["calls"],
        {
            key: (row["family"], row["variants"])
            for key, row in data["selected"].items()
        },
    )


def score(root, data, pool):
    """Include failed lifts explicitly, preserving coverage for every family."""
    selected = data["selected"]
    good = sorted(k for k, row in selected.items() if "failure" not in row)
    results = pool.map(inspect, (root / k for k in good))
    scores = dict(
        zip(good, tqdm(results, total=len(good), desc=str(root)), strict=True)
    )
    for key, row in scores.items():
        if row["scope"] == [None, None]:
            held = selected[key].get("scope") or {}
            if not held and (data["scope"] == "length" or data["calls"]):
                raise ValueError(f"{key}: unknown held scope")
            row["scope"] = [held.get("mode", "forever"), held.get("calls")]
    gates = root / "gates.json"
    if gates.exists():
        gate = read(gates)
        if gate["lifter"] != data["lifter"] or not gate["metrics"]:
            raise ValueError(f"{root}: mismatched gate")
        scores["curated"] = {"metrics": gate["metrics"], "sites": {}, "scope": None}
    return scores


def changes(before, after):
    """Signed sparse differences, including disappearance of a defect class."""
    return {
        name: after.get(name, 0) - before.get(name, 0)
        for name in sorted(before.keys() | after.keys())
        if before.get(name, 0) != after.get(name, 0)
    }


def compare(base, trial):
    """A loss of coverage cannot masquerade as removal of a defect."""
    if ("curated" in base) != ("curated" in trial):
        raise ValueError("inconsistent gate coverage")
    if (
        "curated" in base
        and base["curated"]["metrics"].keys() != trial["curated"]["metrics"].keys()
    ):
        raise ValueError("inconsistent gate metrics")
    delta = {}
    sites = {}
    for key in sorted(base.keys() | trial.keys()):
        if key not in base or key not in trial:
            delta[key] = {"failure": 1 if key in base else -1}
            continue
        a, b = base[key], trial[key]
        if a["scope"] != b["scope"]:
            raise ValueError(f"{key}: different held scope")
        if diff := changes(a["metrics"], b["metrics"]):
            delta[key] = diff
        if diff := changes(a["sites"], b["sites"]):
            sites[key] = diff
    return delta, sites


def signs(delta):
    """Separate wins from costs without adding unlike units."""
    wins, costs = set(), set()
    for target, row in delta.items():
        for name, value in row.items():
            (wins if value < 0 else costs).add((target, name))
    return wins, costs


def conflicts(scores, best):
    """For each outstanding gain intersect the costs of every arm attaining it."""
    costs = []
    arms = defaultdict(list)
    for arm, trial in enumerate(scores):
        gains, losses = signs(compare(scores[best], trial)[0])
        costs.append(losses)
        for gain in sorted(gains):
            arms[gain].append(arm)
    groups = defaultdict(list)
    for gain, owners in arms.items():
        groups[tuple(owners)].append(gain)
    return [
        {"gains": gains, "arms": indices, "common_costs": sorted(common)}
        for indices, gains in groups.items()
        if (common := set.intersection(*(costs[i] for i in indices)))
    ]


def priorities(blocks, selected):
    """Rank same-tune tradeoffs by independent player families, keeping witnesses."""
    pairs = defaultdict(lambda: defaultdict(list))
    for block in blocks:
        losses = defaultdict(list)
        for key, name in block["common_costs"]:
            losses[key].append(name)
        for key, gain in block["gains"]:
            if key in selected:
                for cost in losses[key]:
                    pairs[gain, cost][selected[key]["family"]].append(key)
    return [
        {"gain": gain, "cost": cost, "families": len(families), "witnesses": families}
        for (gain, cost), families in sorted(
            pairs.items(), key=lambda item: (-len(item[1]), item[0])
        )
    ]


def attribution(a, b, sites):
    """Trace changed opportunity counts to the side where the sites are more numerous."""
    result = {}
    for key, row in sites.items():
        for name, value in row.items():
            root, scores = b if value > 0 else a
            group = scores[key]["examples"][name]
            query = f"line:{group['example']['line']}"
            try:
                origin = why.Why(stages.Snapshot(root / key)).answer(query)
            except stages.Bad as exc:
                origin = {"missing": str(exc)}
            result.setdefault(key, {})[name] = {"group": group, "origin": origin}
    return result


def study(roots, scores):
    """Advance only on strict Pareto improvement across every paired tune."""
    best = 0
    rounds = []
    for i, trial in enumerate(scores[1:], 1):
        delta, sites = compare(scores[best], trial)
        gains, costs = signs(delta)
        changed = (delta.keys() | sites.keys()) & scores[best].keys() & trial.keys()
        rounds.append(
            {
                "base": best,
                "arm": i,
                "gains": len(gains),
                "costs": len(costs),
                "delta": delta,
                "sites": sites,
                "attribution": attribution(
                    (roots[best], scores[best]), (roots[i], trial), sites
                ),
                "stages": {
                    k: liftmetrics.evidence(roots[best] / k, roots[i] / k)
                    for k in sorted(changed - {"curated"})
                },
            }
        )
        if gains and not costs:
            best = i
    return {"leader": best, "rounds": rounds, "conflicts": conflicts(scores, best)}


def main(argv=None):
    """Write the paired history, including the exact source of every score."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("baseline", type=Path)
    ap.add_argument("candidates", nargs="+", type=Path)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--json", required=True, type=Path)
    args = ap.parse_args(argv)
    roots = [args.baseline, *args.candidates]
    manifests = list(map(manifest, roots))
    if len({m["timeout"] for m in manifests if "timeout" in m}) > 1:
        ap.error("require identical lift timeout")
    if any(design(m) != design(manifests[0]) for m in manifests[1:]):
        ap.error("require identical sample and scope")
    with ProcessPoolExecutor(
        max_workers=args.jobs, mp_context=multiprocessing.get_context("forkserver")
    ) as pool:
        scores = [score(root, m, pool) for root, m in zip(roots, manifests)]
    report = study(roots, scores)
    report["priorities"] = priorities(report["conflicts"], manifests[0]["selected"])
    report.update(roots=list(map(str, roots)), manifests=manifests, scores=scores)
    args.json.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(
        "shadow leader", roots[report["leader"]], len(report["conflicts"]), "conflicts"
    )


if __name__ == "__main__":
    main()
