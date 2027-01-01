"""The first stage at which two snapshots of one tune differ, and what differs at each.

stagediff.py DIR_A DIR_B [--json]: certified facts, synthetic facts and sides, layout and
cell classes, constructs and folds, and each C function's readability
(docs/triage-tools.md). Exits 0 where nothing differs, 1 where something does, 2 on bad input.
"""

import argparse
import json
import pathlib
import shutil
import subprocess
import sys
from collections import Counter

from jennings_handler import triage
from tqdm import tqdm

from sidlifter import (
    accessors,
    runscope,
    emitmetrics,
    stages,
    why,
)
from sidlifter.constructs import ROOT
from sidlifter.stages import Bad

#: The stages compared, in the order a difference is first looked for.
STAGES = ("S1", "S2", "S3", "S4", "S5")
#: The per-function measures of c-clearly's census.
MEASURES = ("complexity", "lines", "locals", "statements")
#: The changes of one group printed as text; ``--json`` holds them all.
SHOWN = 12


def song_diff(a, b):
    """The difference of two snapshots' certified facts: deity_informant_evidence's
    ``facts.diff`` of the
    pickles where the stack has it and reads both, else of the summaries' elements."""
    diff = stages.has("deity_informant_evidence.facts", "diff")
    x, y = a.pickle(stages.FACTS_PKL), b.pickle(stages.FACTS_PKL)
    if diff is not None and x is not None and y is not None:
        return {
            kind: {k: [list(map(int, key)) for key in keys] for k, keys in d.items()}
            for kind, d in diff(x, y).items()
        }
    return triage.elements_diff(*(s.json(stages.FACTS, {}).get("song") for s in (a, b)))


def synth_diff(a, b):
    """The difference of two snapshots' joined facts and synth sides."""
    return triage.synth_diff(a.json(stages.FACTS, {}), b.json(stages.FACTS, {}))


def memory_diff(a, b):
    """Compare memory models from two lift snapshots."""

    def model(snap):
        return {
            "layout": snap.json(stages.LAYOUT) or {},
            "cells": snap.json(stages.CELLS) or {},
            "because": (snap.json(stages.BECAUSE) or {}).get("records", {}),
        }

    return triage.memory_diff(model(a), model(b))


def construct_key(rec):
    """What names a construct record across two lifts: a variable's addresses, a goto's or
    a trap's instructions and edge."""
    named = rec["addrs"]
    if rec["construct"] != "variable":
        spans = [a for a in rec["addrs"] if not isinstance(a, int)]
        named = [*rec["pcs"], *(rec.get("edge") or ()), *spans]
    return (rec["construct"], *(a if isinstance(a, int) else tuple(a) for a in named))


def constructs(snap):
    """``{key: record}`` of a snapshot's construct records."""
    return {construct_key(r): r for r in snap.constructs or ()}


def lift_diff(a, b):
    """The difference of two snapshots' lifts: constructs added, removed or decided by
    another rule, constants, and the sets of copies whose fold state changed with why.
    """
    ca, cb = constructs(a), constructs(b)
    changed = []
    for key in sorted(ca.keys() | cb.keys(), key=repr):
        x, y = ca.get(key), cb.get(key)
        says = [r and [r["rule"], r["from"]] for r in (x, y)]
        if says[0] != says[1]:
            changed.append(
                {
                    "construct": key[0],
                    "from": says[0],
                    "to": says[1],
                    "in": "b" if y else "a",
                    "record": y or x,
                }
            )
    ia, ib = a.info, b.info
    fixed = sorted(set(ia.get("fixed", ())) ^ set(ib.get("fixed", ())))
    out = {"constructs": changed, "fixed": fixed}
    for label in ("indices", "signed_words", "shared_views"):
        old, new = (i.get("provenance", {}).get(label, []) for i in (ia, ib))
        if old != new:
            out[label] = {"from": old, "to": new}
    diff = stages.has("deity_informant.cgen.folds", "diff")
    ka, kb = (i.get("provenance", {}).get("classes") for i in (ia, ib))
    if diff is None or ka is None or kb is None:
        out["needs"] = ["deity-informant 0.83.0 fold records"]
    else:
        whys = {tuple(r["class"]): r.get("why") for r in (*ka, *kb)}
        out["folds"] = [{**f, "why": whys.get(tuple(f["class"]))} for f in diff(ka, kb)]
    return {k: v for k, v in out.items() if v}


def census(snap):
    """c-clearly's census of a snapshot's C as the readability ratchet takes it."""
    exe = shutil.which("c-clearly")
    if exe is None:
        raise Bad("c-clearly is not installed")
    c = snap.path / stages.C
    args = [
        exe,
        "census",
        "--json",
        "-I",
        str(snap.path),
        "-I",
        str(ROOT / "sidlifter" / "c64"),
    ]
    with accessors.counted([c]) as copies:
        got = subprocess.run(
            [*args, str(*copies)], capture_output=True, text=True, check=False
        )
    if got.returncode:
        raise Bad(f"{c}: census failed: {got.stderr.strip().splitlines()[-1:]}")
    return next(iter(json.loads(got.stdout).values()))


def function_keys(report):
    """``{function: {key: value}}`` of a census report: each function's `MEASURES` and its
    sites counted by class."""
    out = {}
    for measure in MEASURES:
        for fn, n in report.get(measure, {}).items():
            out.setdefault(fn, {})[measure] = n
    for site in report["sites"]:
        if site["cls"] != "cognitive-complexity" and site["function"]:
            keys = out.setdefault(site["function"], {})
            keys[site["cls"]] = keys.get(site["cls"], 0) + 1
    return out


def measured(snap):
    """Sum census measures over each entry and its uniquely owned outlined bodies."""
    where = emitmetrics.spans(snap.text(stages.C))
    fns = snap.info.get("provenance", {}).get("functions", {})
    out = {}
    for name, keys in function_keys(census(snap)).items():
        own = why.owner(fns, name)
        entry = fns[own]["entry"] if own else None
        row = out.setdefault(
            entry if own else name,
            {
                "function": own or name,
                "entry": entry,
                "keys": Counter(),
                "spans": [],
            },
        )
        row["keys"].update(keys)
        if name in where:
            row["spans"].append(where[name])
    return out


def function_diff(a, b, changed):
    """Each C function whose readability differs between two snapshots, matched by
    `measured`'s keys; its census keys as ``[a, b]`` and the `changed` constructs of its
    lines."""
    per = {"a": measured(a), "b": measured(b)}
    out = []
    for key in sorted(per["a"].keys() | per["b"].keys(), key=str):
        x, y = (per[side].get(key, {}).get("keys", {}) for side in "ab")
        moved = {k: [old, new] for k, old, new in triage.deltas(x, y)}
        if not moved:
            continue
        mine = []
        for c in changed:
            spans = per[c["in"]].get(key, {}).get("spans", ())
            if any(lo <= n <= hi for lo, hi in spans for n in c["record"]["lines"]):
                mine.append(c)
        named = per["b"].get(key) or per["a"][key]
        out.append(
            {
                "function": named["function"],
                "entry": named["entry"],
                "keys": moved,
                "pcs": sorted({pc for c in mine for pc in c["record"]["pcs"]}),
                "constructs": mine,
            }
        )
    return out


def compare(a, b):
    """The record of snapshots `a` and `b` (:class:`stages.Snapshot`): their stamps, the
    first stage that differs and each stage's differences."""
    steps = tqdm(STAGES, desc="stagediff", unit="stage", leave=False)
    found = {}
    for stage in steps:
        if stage == "S1":
            got = song_diff(a, b)
        elif stage == "S2":
            got = synth_diff(a, b)
        elif stage == "S3":
            got = memory_diff(a, b)
        elif stage == "S4":
            got = lift_diff(a, b)
        elif a.text(stages.C) == b.text(stages.C):
            got = {}
        else:
            changed = found["S4"].get("constructs", [])
            got = {"c": True, "functions": function_diff(a, b, changed)}
        found[stage] = got
    needs = found["S4"].pop("needs", [])
    return {
        "stamps": [a.json(stages.STAMP), b.json(stages.STAMP)],
        "first": next((s for s in STAGES if found[s]), None),
        "stages": found,
        "needs": needs,
    }


def spell(kind, key):
    """Element `key` of `kind` for reading."""
    if kind in ("executed", "edge", "access"):
        return why.spell(kind, key)
    return f"{kind} {' '.join(why.hx(x) for x in key)}"


def said(value):
    """A value of a change for reading: ``-`` where absent, a pair joined."""
    if value is None:
        return "-"
    return " ".join(map(str, value)) if isinstance(value, list) else str(value)


def numbers(value):
    """An address, or a key's leading addresses, as ``$XXXX``."""
    return why.hx(value) if isinstance(value, int) else why.hxs(value[:2])


def element_lines(diff):
    """The lines of an element difference, grouped by pc (an address for a value kind)."""
    out = []
    for kind, d in diff.items():
        out.append(f"  {kind}: +{len(d['added'])} -{len(d['removed'])}")
        rows = [(key[0], "+", key) for key in d["added"]]
        rows += [(key[0], "-", key) for key in d["removed"]]
        rows.sort(key=lambda r: (r[0], r[1], r[2]))
        by = {}
        for pc, sign, key in rows:
            by.setdefault(pc, []).append(f"{sign}{spell(kind, key)}")
        out += [
            f"    {why.hx(pc)}: {', '.join(v)}" for pc, v in list(by.items())[:SHOWN]
        ]
        if len(by) > SHOWN:
            out.append(f"    ... and {len(by) - SHOWN} more (--json lists them)")
    return out


def change_lines(name, rows, show):
    """The lines of `rows` of group `name`, each spelled by `show`."""
    out = [f"  {name}: {len(rows)}"] + [f"    {show(r)}" for r in rows[:SHOWN]]
    if len(rows) > SHOWN:
        out.append(f"    ... and {len(rows) - SHOWN} more (--json lists them)")
    return out


def construct_line(c):
    """One changed construct for reading."""
    r = c["record"]
    what = why.hxs(r["addrs"] or r["pcs"])
    return f"{c['construct']} {r['c']} {what}: {said(c['from'])} -> {said(c['to'])}"


def text(rec):
    """The lines of record `rec`: the first stage that differs, then each stage."""
    out = [f"first {rec['first'] or 'none'}"]
    held = [runscope.spell((s or {}).get("scope")) for s in rec["stamps"]]
    if held[0] != held[1]:
        out.append(f"scope {held[0]} -> {held[1]}")
    for stage in STAGES:
        got = rec["stages"][stage]
        if not got:
            out.append(f"{stage} same")
            continue
        out.append(f"{stage} differs")
        out += element_lines(got if stage == "S1" else got.get("joined", {}))
        for name in ("sides", "objects", "overruns", "cells", "mirrors"):
            if name in got and stage in ("S2", "S3"):
                key = next(k for k in got[name][0] if k not in ("from", "to"))
                out += change_lines(
                    name,
                    got[name],
                    lambda r, key=key: f"{numbers(r[key])}: {said(r['from'])} -> {said(r['to'])}",
                )
        if "constructs" in got:
            out += change_lines("constructs", got["constructs"], construct_line)
        for key in ("indices", "signed_words", "shared_views"):
            if key in got:
                out.append(
                    f"  {key}: {len(got[key]['from'])} -> {len(got[key]['to'])} records"
                )
        if "fixed" in got:
            out.append(f"  constants changed: {why.hxs(got['fixed'][:SHOWN])}")
        if "folds" in got:
            out += change_lines(
                "folds",
                got["folds"],
                lambda f: f"{why.hxs(f['class'])}: {f['from']} -> {f['to']}"
                + (f" ({f['why']})" if f["why"] else ""),
            )
        if "functions" in got:
            out += change_lines(
                "functions",
                got["functions"],
                lambda f: f"{f['function']}"
                + (f" (entry {why.hx(f['entry'])})" if f["entry"] is not None else "")
                + ": "
                + ", ".join(
                    f"{k} {said(a)} -> {said(b)}" for k, (a, b) in f["keys"].items()
                )
                + (f"; pcs {why.hxs(f['pcs'][:SHOWN])}" if f["pcs"] else ""),
            )
    return out + [f"needs {n}" for n in rec["needs"]]


def main(argv=None):
    """Compare the command line's snapshots; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("a", type=pathlib.Path, help="a snapshot of sidlifter/stages.py")
    p.add_argument("b", type=pathlib.Path, help="another, of the same tune")
    p.add_argument("--json", action="store_true", help="print the record as JSON")
    args = p.parse_args(argv)
    try:
        rec = compare(stages.Snapshot(args.a), stages.Snapshot(args.b))
    except Bad as e:
        print(f"stagediff.py: {e}", file=sys.stderr)
        return 2
    print(json.dumps(rec) if args.json else "\n".join(text(rec)))
    return int(rec["first"] is not None)


if __name__ == "__main__":
    sys.exit(main())
