"""Residue tied to cgen emission and individual instruction sites."""

import numpy as np
from cloudchaymber.masks import runs
from deity_informant.cgen import cost
from jennings_handler import voices

import cflow
import csyntax
import costs

#: The residue kind of each of deity-informant's cost site kinds.
KIND = {"E1": "duplicate-code", "E2": "duplicate-check"}


def sites(info, site):
    """The duplicate-code and duplicate-check sites of a lift's `info`, each made by
    `site(kind, pc, detail)`."""
    return [site(KIND[k], pc, d) for k, pc, d in cost.sites(info["emission"])]


def voice_stores(keep):
    """Certified PC and register pairs for the play states used by cgen."""
    families = []
    if "facts" in keep:
        families = voices.evidence(
            keep["facts"],
            bytes(keep["states"][0].memory),
            layout=keep.get("layout"),
        )["families"]
    return frozenset(
        (store["pc"], store["address"])
        for family in families
        for store in family["stores"]
        if "bank" not in store
    )


def hull_gaps(records, regions, masks, site):
    """Held bytes skipped by a single certified table access, per original PC; ``regions`` is
    the ``(origin, length)`` of each array and row accessor."""
    held = np.zeros(0x10000, bool)
    for mask in masks.values():
        held |= mask
    found = set()
    for record in records:
        kind = record["construct"]
        exact = record.get("exact_runs", ())
        if kind not in ("table-read", "table-write") or len(exact) < 2:
            continue
        name = record["c"]
        if len(record["pcs"]) != 1 or name not in regions:
            continue
        base, size = regions[name]
        lo, end = max(base, exact[0][0]), min(base + size, exact[-1][1] + 1)
        gaps = held[lo:end].copy()
        for first, last in exact:
            if first < end and last >= lo:
                gaps[max(0, first - lo) : last + 1 - lo] = False
        if gaps.any():
            spans = ", ".join(
                f"${lo+a:04X}" if n == 1 else f"${lo+a:04X}-${lo+a+n-1:04X}"
                for a, n in runs(gaps)
            )
            detail = f"{kind} {name} {spans} ({gaps.sum()} B)"
            found.add(site("hull-gap", record["pcs"][0], detail))
    return sorted(found)


def constant_voices(lift, records, functions, site):
    """C constant stores from a proven SID voice family at the attributed PC."""
    if not lift.voice_stores:
        return []
    starts = csyntax.line_starts(lift.unit.text)
    writers = {
        starts[r["lines"][0] - 1] + r["column"] - 1: r["pcs"][0]
        for r in records
        if r["construct"] == "io-write"
        and len(r["pcs"]) == 1
        and r["function"] != "cgen_init"
    }
    out = []
    for nodes in functions:
        for node, _ in nodes:
            if node.get("kind") != "CallExpr" or costs.callee(node) != "io_write":
                continue
            pc = writers.get(lift.unit.span(node)[0])
            a = cflow.constant(node["inner"][1])
            if (pc, a) in lift.voice_stores:
                out.append(
                    site("constant-voice", pc, f"voice register ${a:04X} constant")
                )
    return out
