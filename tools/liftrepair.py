"""Inspect replay losses or reserve a case-directed repair in a development ledger."""

import argparse
from pathlib import Path

from stoneburner import Ledger, decode, encode


def population(cohort, outcomes):
    """Cluster by player family and refuse censored observations."""
    if cohort.keys() != outcomes.keys() or None in outcomes.values():
        raise ValueError("repair requires complete lift and replay outcomes")
    return [(key, cohort[key][0], ok) for key, ok in outcomes.items()]


def schedule(ledger, study, options, ttl):
    """Reserve the highest ranked eligible intervention using the study budget."""
    cohort = ledger.plan(study)["cohort"]

    def replay(_proposal, witnesses):
        paired = witnesses.get("/native/cases")
        if not paired:
            raise ValueError("re-export the paired replay report with liftbundle")
        base, trial = paired
        return population(cohort, base), population(cohort, trial)

    state = ledger.resume(study, gate="replay", population=replay)
    if state.active:
        raise ValueError("finish the active lease before planning another repair")
    if state.book is None:
        raise ValueError("import a development comparison first")
    choices = (
        (row["arm"], row["parent"], row["intervention"], row["targets"])
        for row in options
    )
    result = state.book.plan(choices, state.remaining)
    if "proposal" in result:
        lease = ledger.ask(
            study, [result["proposal"]], ttl=ttl, revision=state.revision
        )
        if lease is None:
            raise ValueError("proposal unavailable, refresh the study")
        result = {"lease": lease}
    return dict(result, history=state.book.history)


def main(argv=None):
    """Emit a JSON decision with lineage or the outstanding regressions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("study")
    parser.add_argument("--options", type=Path)
    parser.add_argument("--ttl", type=int, default=3600)
    args = parser.parse_args(argv)
    options = decode(args.options.read_bytes()) if args.options else []
    with Ledger(args.db) as ledger:
        result = schedule(ledger, args.study, options, args.ttl)
    print(encode(result).decode())


if __name__ == "__main__":
    main()
