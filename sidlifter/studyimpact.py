"""Describe matched replay quality against a fixed baseline by player family."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from tqdm import tqdm

from sidlifter import liftstudy


def impact(selected, before, after):
    """Keep opposite shifts in one family visible, even when totals cancel."""
    shifts = defaultdict(set)
    for key, count in before.items():
        delta = after[key] - count
        if delta:
            shifts[selected[key]["family"]].add(delta > 0)
    return {
        "before": sum(before.values()),
        "after": sum(after.values()),
        "lower": sorted(k for k, signs in shifts.items() if signs == {False}),
        "higher": sorted(k for k, signs in shifts.items() if signs == {True}),
        "mixed": sorted(k for k, signs in shifts.items() if len(signs) == 2),
    }


def outcomes(selected, scores):
    """Identify reference-matching runs and account for all screened failures."""
    return {
        key: scores[key]["replay"]["status"] if key in scores else "unlifted"
        for key in selected
    }


def paired(selected, base, arm):
    """Only compare measurements where both generated players matched the SID."""
    left, right = (outcomes(selected, scores) for scores in (base, arm))
    good, trial = ({k for k, v in rows.items() if v == "ok"} for rows in (left, right))
    common = sorted(good & trial)
    result = {
        "outcomes": Counter(right.values()),
        "lost": sorted(good - trial),
        "gained": sorted(trial - good),
        "paired": len(common),
        "families": len({selected[k]["family"] for k in common}),
    }
    for group in ("metrics", "sites"):
        keys = {m for s in (base, arm) for k in common for m in s[k][group]}
        result[group] = {
            m: impact(
                selected,
                {k: base[k][group].get(m, 0) for k in common},
                {k: arm[k][group].get(m, 0) for k in common},
            )
            for m in sorted(keys)
        }
    return result


def main(argv=None):
    """Summarize a replayed study without changing its eligibility decisions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    report = liftstudy.read(args.report)
    if not report.get("replay_calls"):
        parser.error("require replay evidence")
    selected = report["manifests"][0]["selected"]
    base, *arms = report["scores"]
    rows = [paired(selected, base, arm) for arm in tqdm(arms, unit="arm")]
    print(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
