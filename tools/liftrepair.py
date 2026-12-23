"""Inspect replay losses or reserve a case-directed repair in a development ledger."""

import argparse
from contextlib import closing
from pathlib import Path

from stoneburner import Repairs
from stoneburner.contract import decode, encode
from stoneburner.ledger import Ledger
from tqdm import tqdm


def population(cohort, outcomes):
    """Cluster by player family and refuse censored observations."""
    if cohort.keys() != outcomes.keys() or None in outcomes.values():
        raise ValueError("repair requires complete lift and replay outcomes")
    return [(key, cohort[key][0], ok) for key, ok in outcomes.items()]


def rebuild(ledger, view):
    """Recover lineage from the current revision's leases and verified witnesses."""
    study = view["study"]
    cohort = ledger.plan(study)["cohort"]
    book = None
    reference = None
    for item in tqdm(ledger.history(study), desc="lineage", unit="arm"):
        if item["revision"] != view["revision"] or item["state"] == "expired":
            continue
        if item["state"] == "active":
            raise ValueError("finish the active lease before planning another repair")
        proposal = item["proposal"]
        result = ledger.explain(
            study, proposal["arm"], gate="replay", revision=view["revision"]
        )
        paired = result["witnesses"].get("/native/cases")
        if not paired:
            raise ValueError("re-export the paired replay report with liftbundle")
        base, trial = paired
        if book is None:
            reference = base
            book = Repairs(view["baseline"], population(cohort, base))
        elif base != reference:
            raise ValueError("changed repair reference")
        book.observe(proposal, population(cohort, trial))
    if book is None:
        raise ValueError("import a development comparison first")
    return book


def schedule(ledger, study, options, ttl):
    """Reserve the highest ranked eligible intervention using the study budget."""
    view = ledger.show(study)
    book = rebuild(ledger, view)
    remaining = view["budget"] - view["spent"]
    choices = (
        (row["arm"], row["parent"], row["intervention"], row["targets"])
        for row in options
    )
    result = book.plan(choices, remaining)
    if "proposal" in result:
        lease = ledger.ask(study, [result["proposal"]], ttl=ttl)
        if lease is None:
            raise ValueError("proposal unavailable, refresh the study")
        result = {"lease": lease}
    return dict(result, history=book.history)


def main(argv=None):
    """Emit a JSON decision with lineage or the outstanding regressions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("study")
    parser.add_argument("--options", type=Path)
    parser.add_argument("--ttl", type=int, default=3600)
    args = parser.parse_args(argv)
    options = decode(args.options.read_bytes()) if args.options else []
    ledger = Ledger(args.db)
    with closing(ledger.db):
        result = schedule(ledger, args.study, options, args.ttl)
    print(encode(result).decode())


if __name__ == "__main__":
    main()
