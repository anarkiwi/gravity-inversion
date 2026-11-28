"""Every byte of a tune's image accounted for, by what play's runs do with it.

ledger.py PSID... [--json PATH] [--layout JSON] [--jobs N]: per song state and in union, each
byte of the image is an instruction run by the certificate, by forcing or by a patched run, song
data, a transfer target the player loads, state, or never touched (docs/diagnostics.md).
"""

import argparse
import json
import os
import pathlib

import numpy as np
from jennings.coverage.cfg import instruction_bytes

import forced
import walkback

#: The byte classes, in the order a byte takes the first that holds.
CLASSES = ("certified", "forced", "patched", "state", "target", "song", "untouched")
#: The class of a byte outside the image.
OUTSIDE = 255


def classify(mem, span, edges, log, targets):  # pylint: disable=too-many-arguments
    """uint8 [65536]: each byte of `span`'s :data:`CLASSES` index, :data:`OUTSIDE` beyond
    it; `edges` the certified, forced and patched edge keys over `mem`, `log` the access keys
    of the certified and patched runs, `targets` the load sites of transfer targets."""
    out = np.full(0x10000, OUTSIDE, np.uint8)
    left = span.copy()
    stored = np.zeros(0x10000, bool)
    stored[log[log >> 16 & 1 == 1] & 0xFFFF] = True
    loads = log[log >> 16 & 1 == 0]
    loaded, target = np.zeros((2, 0x10000), bool)
    loaded[loads & 0xFFFF] = True
    target[loads[np.isin(loads >> 17, list(targets))] & 0xFFFF] = True
    masks = [instruction_bytes(mem, forced.starts(e)) for e in edges]
    for k, mask in enumerate([*masks, stored, target, loaded, np.ones(0x10000, bool)]):
        out[left & mask] = k
        left &= ~mask
    return out


def runs(mask):
    """``[first, last]`` of each maximal run of set bytes of `mask`, ascending."""
    edge = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return np.stack([np.flatnonzero(edge == 1), np.flatnonzero(edge == -1) - 1], 1)


def counts(classes):
    """{class: bytes} of `classes`, the image only."""
    n = np.bincount(classes[classes != OUTSIDE], minlength=len(CLASSES))
    return dict(zip(CLASSES, n.tolist()))


def ledger(w):
    """(per-state classes, union classes) of :class:`walkback.Walked` `w`."""
    mem = np.frombuffer(w.states[0], np.uint8)
    empty = np.zeros(0, np.int64)
    per = []
    for s, (edges, _, _) in enumerate(w.proofs):
        mine = [r for r in w.search.runs if r[0] == s]
        patched = np.unique(np.concatenate([empty, *(r[1] for r in mine)]))
        extra = w.forced[s] if s < len(w.forced) else empty
        log = np.concatenate([w.logs[s], *(r[2] for r in mine)])
        per.append((edges, extra, patched, log))
    union = [np.unique(np.concatenate([p[k] for p in per])) for k in range(4)]
    targets = w.search.targets
    each = [classify(mem, w.span, p[:3], p[3], targets) for p in per]
    return each, classify(mem, w.span, union[:3], union[3], targets)


def layout_check(classes, layout):
    """{name: [first, last] runs never touched} inside the layout's `code` range and each
    of its tables, orderlists and patterns that has any."""
    untouched = classes == CLASSES.index("untouched")
    spans = [("code", *layout["code"])] + [
        (t["name"], t["address"], t["address"] + t["length"])
        for key in ("tables", "orderlists", "patterns")
        for t in layout.get(key, ())
    ]
    out = {}
    for name, lo, hi in spans:
        mask = np.zeros(0x10000, bool)
        mask[lo:hi] = untouched[lo:hi]
        if mask.any():
            out[name] = runs(mask).tolist()
    return out


def report(psid, jobs=1, layout=None):
    """The JSON-ready ledger of `psid`: byte counts per class per song state and in union,
    the never-touched runs of the union, and with `layout` (gtpack's) those per span; only
    `uncertified` where play has neither a certificate nor a plain run."""
    try:
        w = walkback.walked(psid, jobs)
    except forced.Uncertified as e:
        return {"uncertified": str(e)}
    each, union = ledger(w)
    out = {"states": [counts(c) for c in each], "union": counts(union)}
    if w.uncertified is not None:
        out["uncertified"] = w.uncertified
    out["untouched"] = runs(union == CLASSES.index("untouched")).tolist()
    if layout is not None:
        out["layout"] = layout_check(union, layout)
    return out


def _layout(path, given):
    """The layout JSON for the PSID at `path`: `given`, else a gtpack layout beside it."""
    beside = path.with_suffix(".json")
    if given is None and beside.exists():
        data = json.loads(beside.read_text("utf-8"))
        return data if "tables" in data and "code" in data else None
    return None if given is None else json.loads(given.read_text("utf-8"))


def _span(lo, hi):
    """``$lo-$hi`` (inclusive)."""
    return f"${lo:04X}" if lo == hi else f"${lo:04X}-${hi:04X}"


def main(argv=None):
    """Command line entry."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    ap.add_argument("psid", type=pathlib.Path, nargs="+")
    ap.add_argument("--json", type=pathlib.Path)
    ap.add_argument("--layout", type=pathlib.Path, help="gtpack layout JSON")
    ap.add_argument("--jobs", type=int, default=len(os.sched_getaffinity(0)))
    args = ap.parse_args(argv)
    out = {}
    for p in args.psid:
        lay = _layout(p, args.layout if len(args.psid) == 1 else None)
        out[str(p)] = report(p.read_bytes(), max(1, args.jobs), lay)
    if args.json:
        args.json.write_text(json.dumps(out, indent=1), "utf-8")
    for name, r in out.items():
        print(f"{pathlib.Path(name).stem}: {r.get('uncertified', 'certified')}")
        if "union" not in r:
            continue
        print("  state " + " ".join(f"{c:>10}" for c in CLASSES))
        rows = [*enumerate(r["states"]), ("union", r["union"])]
        for k, row in rows:
            print(f"  {k:>5} " + " ".join(f"{row[c]:>10}" for c in CLASSES))
        gaps = " ".join(_span(lo, hi) for lo, hi in r["untouched"])
        print(f"  untouched runs {len(r['untouched'])}: {gaps}")
        for span, got in r.get("layout", {}).items():
            print(f"  untouched in {span}: " + " ".join(_span(*g) for g in got))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
