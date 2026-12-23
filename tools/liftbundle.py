"""Freeze, export or archive paired lift studies with Stoneburner."""

import argparse
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from jsonpointer import JsonPointer
from stoneburner import exact_bundle
from stoneburner.contract import decode, digest, encode
from stoneburner.ledger import Ledger
from tqdm import tqdm
from wayward_eagle.census import CLASSES, COGNITIVE

import liftstudy
import stagediff

CURATED_SCALE = 10000
REQUIRED = {
    *stagediff.MEASURES,
    "opacity",
    "traps",
    "overruns",
    "unbounded",
    "unmirrored",
    "unknown_access",
}


def identity(manifest):
    """Identify the installed stack and its table selection."""
    return digest(encode([manifest["lifter"], manifest.get("stages") or "detected"]))


def check(manifest, scores, calls):
    """Require exactly the successful tunes, including their declared replay evidence."""
    good = {key for key, row in manifest["selected"].items() if "failure" not in row}
    if len(good) != manifest["lifted"] or good != scores.keys() - {"curated"}:
        raise ValueError("incomplete scores")
    if calls is not None and (
        not isinstance(calls, int) or isinstance(calls, bool) or calls <= 0
    ):
        raise ValueError("invalid replay scope")
    for key in good:
        score = scores[key]
        metrics = score["metrics"]
        if (
            not REQUIRED.issubset(metrics)
            or not metrics.keys()
            <= REQUIRED.union(CLASSES, {"replay_failure"}) - {COGNITIVE}
            or any(
                not isinstance(value, int) or isinstance(value, bool) or value < 0
                for value in metrics.values()
            )
        ):
            raise ValueError("invalid lift metrics")
        if calls is None:
            if "replay" in score or "replay_failure" in metrics:
                raise ValueError("undeclared replay")
            continue
        replay = score.get("replay", {})
        status = replay.get("status")
        if (
            status not in ("ok", "trap", "mismatch", "error")
            or metrics.get("replay_failure") != int(status != "ok")
            or (status in ("ok", "mismatch") and replay.get("calls") != calls)
        ):
            raise ValueError(f"{key}: inconsistent replay")


def plan_for(report, budget):
    """Freeze comparable coordinates across challengers, independent of arm order."""
    manifests, scores = report["manifests"], report["scores"]
    if len(scores) != len(manifests) or len(scores) < 2 or budget < len(scores) - 1:
        raise ValueError("need a challenger and sufficient budget")
    base = manifests[0]
    design = liftstudy.design(base)
    calls = report.get("replay_calls")
    if len(set(map(identity, manifests))) != len(manifests):
        raise ValueError("indistinguishable arms")
    curated = scores[0].get("curated", {}).get("metrics", {}).keys()
    for manifest, arm in zip(manifests, scores, strict=True):
        check(manifest, arm, calls)
        if (
            liftstudy.design(manifest) != design
            or any(manifest.get(k) != base.get(k) for k in ("timeout", "retry_budget"))
            or set(manifest.get("retried", {})) != set(base.get("retried", {}))
        ):
            raise ValueError("incompatible sample or limits")
        if arm.get("curated", {}).get("metrics", {}).keys() != curated:
            raise ValueError("incompatible curated metrics")
    return freeze(base, calls, budget, curated)


def freeze(base, calls, budget, curated=()):
    """Define the complete sparse census before observing candidate scores."""
    design = liftstudy.design(base)
    if not design[2] or budget < 1 or (calls is not None and calls < 1):
        raise ValueError("empty sample or invalid budget or replay scope")
    axes = REQUIRED.union(CLASSES, {"lifted"}) - {COGNITIVE}
    if calls is not None:
        axes.add("replay_failure")
    inventory = {(group, key) for group in design[2] for key in axes}
    inventory.update(("curated", key) for key in curated)
    return {
        "project": "gravity-inversion",
        "scope": "development",
        "budget": budget,
        "protocol": {
            "evaluator": "liftstudy/3",
            "stoneburner_exact_v1": {
                key: "max" if key == "lifted" else "min" for _, key in inventory
            },
            "stoneburner_paired_v1": {
                key: "lifted"
                for group, key in inventory
                if group != "curated" and key != "lifted"
            },
            "stoneburner_censored_v1": True,
            "curated_scale": CURATED_SCALE,
            "scope": design[:2],
            "timeout": base.get("timeout"),
            "retry_budget": base.get("retry_budget"),
            "replay_calls": calls,
            "quality": "paired successes only",
            "censored": "timeout",
        },
        "cohort": design[2],
        "retries": sorted(base.get("retried", {})),
        "units": sorted({row["family"] for row in base["selected"].values()}),
        "coordinates": [
            {"group": g, "key": k, "role": "required"} for g, k in sorted(inventory)
        ],
        "gates": ["replay", "limits"],
    }


def pointer(*parts):
    """Escape native keys, including slashes in metric names."""
    return JsonPointer.from_parts(list(map(str, parts))).path


def measurement(group, key, manifest, scores):
    """Keep absent costs null and sparse census classes zero on successful lifts."""
    if group == "curated":
        scaled = Decimal(str(scores[group]["metrics"][key])) * CURATED_SCALE
        if scaled != int(scaled):
            raise ValueError("curated metric exceeds codemetrics precision")
        return int(scaled)
    outcome = manifest["selected"][group]
    if key == "lifted":
        return (
            None
            if outcome.get("failure") == "timeout"
            else int("failure" not in outcome)
        )
    return scores[group]["metrics"].get(key, 0) if group in scores else None


def pairs(plan, manifests, scores, stages):
    """Link each measured pair to its manifest or directly compared stage record."""
    values, links = {}, {}
    for metric in plan["coordinates"]:
        group, key = metric["group"], metric["key"]
        pair = [measurement(group, key, m, s) for m, s in zip(manifests, scores)]
        values.setdefault(group, {})[key] = pair
        paths = [pointer("measurements", group, key)]
        if key == "lifted":
            paths.extend(
                pointer("native", "manifests", i, "selected", group) for i in range(2)
            )
        elif pair[0] != pair[1] and stages.get(group):
            paths.append(pointer("native", "stages", group, "first"))
            if stages[group].get("edges"):
                paths.append(pointer("native", "stages", group, "edges"))
        links[group, key] = paths
    return values, links


def cases(manifest, scores):
    """Pair lift and replay as one end-to-end success per tune."""
    result = {}
    for key, row in manifest["selected"].items():
        if "failure" in row:
            result[key] = None if row["failure"] == "timeout" else False
        else:
            status = scores[key].get("replay", {}).get("status")
            result[key] = None if status in (None, "error") else status == "ok"
    return result


def gates(manifests, scores, calls):
    """A failed replay disqualifies a candidate even if the baseline also failed."""
    replay = {"key": "replay", "verdict": "untested"}
    if calls and scores[1].keys() - {"curated"}:
        failed = [
            key
            for key, row in sorted(scores[1].items())
            if key != "curated" and row["metrics"]["replay_failure"]
        ]
        replay["verdict"] = "fail" if failed else "pass"
        if failed:
            replay["witnesses"] = [
                pointer("native", "scores", i, key, "replay")
                for key in failed
                for i, arm in enumerate(scores)
                if key in arm
            ]
    if calls:
        replay.setdefault("witnesses", []).append(pointer("native", "cases"))
    known = all(m.get("timeout") is not None for m in manifests)
    return [replay, {"key": "limits", "verdict": "pass" if known else "untested"}]


def export(report, candidate, plan, directory, lease=None):
    """Compare directly to arm zero, retaining only evidence from this pair."""
    manifests, scores = (
        [report[k][0], report[k][candidate]] for k in ("manifests", "scores")
    )
    _, sites = liftstudy.compare(*scores)
    if report.get("replay_calls"):
        for key in scores[0].keys() & scores[1].keys() - {"curated"}:
            left, right = (arm[key]["replay"] for arm in scores)
            if left.get("song") != right.get("song") and "error" not in (
                left["status"],
                right["status"],
            ):
                raise ValueError(f"{key}: replay song mismatch")
    direct = next(
        (
            r
            for r in report.get("rounds", ())
            if r["base"] == 0 and r["arm"] == candidate
        ),
        {},
    )
    evidence = {
        "manifests": manifests,
        "scores": scores,
        "sites": sites,
        "stages": direct.get("stages", {}),
        "attribution": direct.get("attribution", {}),
    }
    if lease is not None:
        if (
            plan["scope"] != "development"
            or lease["study"] != digest(encode(plan))
            or lease["baseline"] != identity(manifests[0])
            or lease["proposal"]["arm"] != identity(manifests[1])
        ):
            raise ValueError("lease does not match the development pair")
        evidence["proposal"] = lease["proposal"]
    if report.get("replay_calls"):
        evidence["cases"] = [cases(m, s) for m, s in zip(manifests, scores)]
    values, links = pairs(plan, manifests, scores, evidence["stages"])
    return exact_bundle(
        directory,
        plan,
        *map(identity, manifests),
        values,
        gates(manifests, scores, report.get("replay_calls")),
        evidence,
        witnesses=links,
    )


def archive(report, out, budget):
    """Build a private ledger, preserving the native rolling leader separately."""
    plan = plan_for(report, budget)
    out.mkdir(parents=True)
    paths = []
    for i in tqdm(range(1, len(report["scores"])), desc="pair", unit="arm"):
        paths.append(out / str(i))
        export(report, i, plan, paths[-1])
    ledger = Ledger(out / "study.sqlite")
    with closing(ledger.db):
        study = ledger.register(
            paths[0] / "plan.json", identity(report["manifests"][0])
        )
        for path in tqdm(paths, desc="import", unit="arm"):
            ledger.ingest(path)
        summary = ledger.show(study)
    summary.update(
        arms_by_index=list(map(identity, report["manifests"])),
        native_leader=report["leader"],
    )
    (out / "summary.json").write_bytes(encode(summary))
    return study


def main(argv=None):
    """Write all direct development comparisons and their ledger."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("out", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--budget", type=int)
    mode.add_argument("--plan", type=Path)
    parser.add_argument("--lease", type=Path)
    args = parser.parse_args(argv)
    if args.lease and not args.plan:
        parser.error("--lease requires --plan")
    report = decode(args.report.read_bytes())
    if args.plan is None:
        print(archive(report, args.out, args.budget))
        return
    plan = decode(args.plan.read_bytes())
    expected = plan_for(report, plan["budget"])
    if plan["scope"] == "confirmation":
        expected["scope"] = "confirmation"
    if len(report["scores"]) != 2 or encode(expected) != encode(plan):
        parser.error("expected one pair matching the frozen plan")
    lease = decode(args.lease.read_bytes()) if args.lease else None
    export(report, 1, plan, args.out, lease)


if __name__ == "__main__":
    main()
