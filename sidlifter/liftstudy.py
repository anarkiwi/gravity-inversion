"""Compare a sequence of shadow lifters on a frozen player sample."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path

from tqdm import tqdm

from sidlifter import (
    discovery,
    liftmetrics,
    lifttriage,
    stages,
    studyreplay,
    why,
)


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


def location(root, data, key):
    """Resolve paired retry artifacts without changing the original evidence."""
    if key in data.get("retried", {}):
        return Path(data["retry_root"]) / key
    return root / key


def matched(roots, manifests, directory):
    """Overlay both sides of every timeout with a complete matched retry cohort."""
    keys = set().union(*(censored(m) for m in manifests))
    budgets = set()
    for i, m in enumerate(manifests):
        root = directory / str(i)
        run = manifest(root)
        budgets.add((run["jobs"], run["timeout"]))
        cohort = {k: m["selected"][k] for k in keys}
        if (
            run["lifter"] != m["lifter"]
            or run.get("stages") != m.get("stages")
            or design(run) != design({**m, "selected": cohort})
        ):
            raise ValueError(f"{roots[i]}: incompatible retry")
        m.update(
            retried=cohort,
            retry_root=str(root),
            retry_budget=[run["jobs"], run["timeout"]],
        )
        m["selected"].update(run["selected"])
        m["lifted"] = sum("failure" not in row for row in m["selected"].values())
        m.pop("represented", None)
    if len(budgets) != 1:
        raise ValueError("different retry budgets")


def censored(data):
    """Censored observations are never counted as quality deltas."""
    return {k for k, row in data["selected"].items() if row.get("failure") == "timeout"}


def score(root, data, pool, replay=None):
    """Include failed lifts explicitly, preserving coverage for every family."""
    selected = data["selected"]
    good = sorted(k for k, row in selected.items() if "failure" not in row)
    results = pool.map(inspect, (location(root, data, k) for k in good))
    scores = dict(
        zip(good, tqdm(results, total=len(good), desc=str(root)), strict=True)
    )
    for key, row in scores.items():
        row["path"] = str(location(root, data, key))
        if row["scope"] == [None, None]:
            held = selected[key].get("scope") or {}
            if not held and (data["scope"] == "length" or data["calls"]):
                raise ValueError(f"{key}: unknown held scope")
            row["scope"] = [held.get("mode", "forever"), held.get("calls")]
    if replay:
        hvsc, calls = replay
        futures = {
            k: pool.submit(
                studyreplay.replay,
                location(root, data, k),
                hvsc / selected[k]["path"],
                calls,
            )
            for k in good
        }
        for key in tqdm(good, desc="replay"):
            row = scores[key]
            row["replay"] = futures[key].result()
            row["metrics"]["replay_failure"] = int(row["replay"]["status"] != "ok")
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
        if liftmetrics.OPTIONAL.intersection(a["metrics"].keys() ^ b["metrics"].keys()):
            raise ValueError(f"{key}: different lift metrics")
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


def conflicts(scores, best, timeouts):
    """For each outstanding gain intersect the costs of every arm attaining it."""
    costs = []
    arms = defaultdict(list)
    for arm, trial in enumerate(scores):
        delta, _ = compare(scores[best], trial)
        for key in timeouts[arm] | timeouts[best]:
            delta.pop(key, None)
        gains, losses = signs(delta)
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
                origin = why.Why(
                    stages.Snapshot(scores[key].get("path", root / key))
                ).answer(query)
            except stages.Bad as exc:
                origin = {"missing": str(exc)}
            result.setdefault(key, {})[name] = {"group": group, "origin": origin}
    return result


def study(roots, scores, timeouts=None):
    """Advance only on strict Pareto improvement across every paired tune."""
    timeouts = timeouts or [set() for _ in scores]
    best = 0
    rounds = []
    for i, trial in enumerate(scores[1:], 1):
        delta, sites = compare(scores[best], trial)
        uncertain = timeouts[best] | timeouts[i]
        for key in uncertain:
            delta.pop(key, None)
        failed = sorted(
            k for k, row in trial.items() if row["metrics"].get("replay_failure")
        )
        gains, costs = signs(delta)
        changed = (delta.keys() | sites.keys()) & scores[best].keys() & trial.keys()
        rounds.append(
            {
                "base": best,
                "timeouts": sorted(uncertain),
                "replay_failures": failed,
                "arm": i,
                "gains": len(gains),
                "costs": len(costs),
                "delta": delta,
                "sites": sites,
                "attribution": attribution(
                    (roots[best], scores[best]), (roots[i], trial), sites
                ),
                "stages": {
                    k: liftmetrics.evidence(
                        Path(scores[best][k].get("path", roots[best] / k)),
                        Path(trial[k].get("path", roots[i] / k)),
                    )
                    for k in sorted(changed - {"curated"})
                },
            }
        )
        if gains and not costs and not uncertain and not failed:
            best = i
    return {
        "leader": best,
        "rounds": rounds,
        "conflicts": conflicts(scores, best, timeouts),
    }


def main(argv=None):
    """Write the paired history, including the exact source of every score."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("baseline", type=Path)
    ap.add_argument("candidates", nargs="+", type=Path)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--retries", type=Path, help="matched studyretry output")
    ap.add_argument("--replay", type=Path, help="HVSC root")
    ap.add_argument("--calls", type=int, help="play calls for replay")
    ap.add_argument("--json", required=True, type=Path)
    args = ap.parse_args(argv)
    if (args.replay is None) != (args.calls is None) or (
        args.calls is not None and args.calls <= 0
    ):
        ap.error("use --replay ROOT with positive --calls")
    replay = (args.replay, args.calls) if args.replay else None
    roots = [args.baseline, *args.candidates]
    manifests = list(map(manifest, roots))
    if len({m["timeout"] for m in manifests if "timeout" in m}) > 1:
        ap.error("require identical lift timeout")
    if any(design(m) != design(manifests[0]) for m in manifests[1:]):
        ap.error("require identical sample and scope")
    if args.retries:
        matched(roots, manifests, args.retries)
    with ProcessPoolExecutor(
        max_workers=args.jobs, mp_context=multiprocessing.get_context("forkserver")
    ) as pool:
        scores = [score(root, m, pool, replay) for root, m in zip(roots, manifests)]
    report = study(roots, scores, list(map(censored, manifests)))
    report["replay_calls"] = args.calls
    report["priorities"] = priorities(report["conflicts"], manifests[0]["selected"])
    report.update(roots=list(map(str, roots)), manifests=manifests, scores=scores)
    args.json.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(
        "shadow leader", roots[report["leader"]], len(report["conflicts"]), "conflicts"
    )


if __name__ == "__main__":
    main()
