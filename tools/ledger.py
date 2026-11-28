"""Every byte of a tune's image accounted for, by what play's and init's runs do with it.

ledger.py PSID... [--json PATH] [--layout JSON] [--jobs N]: per song state and in union, each
byte by the first run class, init class or fill that holds; the never-touched rest split into
unrun code candidates and the unexplained (docs/forced.md#ledger).
"""

import argparse
import functools
import json
import os
import pathlib

import numpy as np
from deity_informant import postinit
from jennings.coverage.cfg import JMP, JSR, instruction_bytes
from jennings.devices.mpu6502 import MPU
from jennings.disassembler import Disassembler
from pysidtracker.header import parse_sid_header

import entries
import forced
import sidtrace
import transliterate
import walkback

#: The byte classes, in the order a byte takes the first that holds.
CLASSES = (
    "certified",
    "forced",
    "patched",
    "entry",
    "state",
    "target",
    "song",
    "init",
    "init_state",
    "init_data",
    "fill",
    "untouched",
)
#: The class of a byte outside the image.
OUTSIDE = 255
#: The fewest bytes of one value a fill run has.
FILL = 8
#: The bytes of an unexplained run its preview shows.
PREVIEW = 16


def init_runs(psid, states):
    """bool [state, 4, 65536]: per state of `states` (the distinct states init leaves), init's
    instruction starts and their bytes, its loads and its stores over the songs leaving it,
    on the machine tools/transliterate.py lifts from."""
    _, init, _, _ = sidtrace.psid_parts(psid)
    traces = []
    machine = functools.partial(
        transliterate.c64_init, sid_model=sidtrace.header_model(psid), trace=traces
    )
    boot = bytes(sidtrace.boot_ram(psid))
    got = postinit.run(
        boot,
        init,
        range(parse_sid_header(psid).songs),
        transliterate.VOLATILE,
        machine,
    )
    index = {bytes(s): k for k, s in enumerate(states)}
    out = np.zeros((len(states), 4, 0x10000), bool)
    for state, (pcs, log) in zip(got.states, traces):
        k = index[bytes(state)]
        out[k, 0, pcs] = True
        out[k, 2 + (log >> 16 & 1), log & 0xFFFF] = True
    for k in out:
        k[1] = instruction_bytes(np.frombuffer(boot, np.uint8), k[0])
    return out


def classify(mem, span, edges, log, targets, *, init):
    """uint8 [65536]: each byte of `span`'s :data:`CLASSES` index, :data:`OUTSIDE` beyond
    it; `edges` the certified, forced, patched and entry edge keys over `mem`, `log` the access keys
    of the certified and patched runs, `targets` the load sites of transfer targets, `init`
    one state's :func:`init_runs`."""
    out = np.full(0x10000, OUTSIDE, np.uint8)
    left = span.copy()
    stored = np.zeros(0x10000, bool)
    stored[log[log >> 16 & 1 == 1] & 0xFFFF] = True
    loads = log[log >> 16 & 1 == 0]
    loaded, target = np.zeros((2, 0x10000), bool)
    loaded[loads & 0xFFFF] = True
    target[loads[np.isin(loads >> 17, list(targets))] & 0xFFFF] = True
    masks = [instruction_bytes(mem, forced.starts(e)) for e in edges]
    masks += [stored, target, loaded, init[1], init[3], init[2]]
    for k, mask in enumerate(masks):
        out[left & mask] = k
        left &= ~mask
    filled = fill(mem, left)
    out[filled] = CLASSES.index("fill")
    out[left & ~filled] = CLASSES.index("untouched")
    return out


def fill(mem, left):
    """bool [65536]: the bytes of `left` in maximal runs of one value of `mem` within it at
    least :data:`FILL` long."""
    joined = left & np.concatenate([[False], (mem[1:] == mem[:-1]) & left[:-1]])
    seg = np.cumsum(~joined)
    big = np.bincount(seg) >= FILL
    return left & big[seg]


def runs(mask):
    """``[first, last]`` of each maximal run of set bytes of `mask`, ascending."""
    edge = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return np.stack([np.flatnonzero(edge == 1), np.flatnonzero(edge == -1) - 1], 1)


def counts(classes):
    """{class: bytes} of `classes`, the image only."""
    n = np.bincount(classes[classes != OUTSIDE], minlength=len(CLASSES))
    return dict(zip(CLASSES, n.tolist()))


def ledger(w, init, entry=None):
    """(per-state classes, union classes, union instruction starts run) of
    :class:`walkback.Walked` `w`, its :func:`init_runs` `init` and per state the edge keys
    of its entry runs `entry` (:class:`entries.Runs`), none where None."""
    mem = np.frombuffer(w.states[0], np.uint8)
    empty = np.zeros(0, np.int64)
    per = []
    for s, (edges, _, _) in enumerate(w.proofs):
        mine = [r for r in w.search.runs if r[0] == s]
        patched = np.unique(np.concatenate([empty, *(r[1] for r in mine)]))
        extra = w.forced[s] if s < len(w.forced) else empty
        log = np.concatenate([w.logs[s], *(r[2] for r in mine)])
        per.append((edges, extra, patched, empty if entry is None else entry[s], log))
    union = [np.unique(np.concatenate([p[k] for p in per])) for k in range(5)]
    targets = w.search.targets
    each = [
        classify(mem, w.span, p[:4], p[4], targets, init=i) for p, i in zip(per, init)
    ]
    both = init.any(axis=0)
    ran = forced.starts(np.concatenate(union[:4])) | both[0]
    return each, classify(mem, w.span, union[:4], union[4], targets, init=both), ran


def transfers(mem, starts):
    """(sources, targets) int64 of the direct transfers of the instructions starting where
    `starts` is set: both sides of each branch, ``JMP`` and ``JSR`` operands."""
    pcs = np.flatnonzero(starts)
    op = mem[pcs]
    lo = mem[(pcs + 1) & 0xFFFF].astype(np.int64)
    word = lo | mem[(pcs + 2) & 0xFFFF].astype(np.int64) << 8
    branch = np.isin(op, forced.BRANCH)
    rel = (pcs + 2 + lo - (lo >= 0x80) * 0x100) & 0xFFFF
    sel = branch | (op == JMP) | (op == JSR)
    src = np.concatenate([pcs[sel], pcs[branch]])
    return src, np.concatenate([np.where(branch, rel, word)[sel], pcs[branch] + 2])


def left_over(classes, mem, starts):
    """(unrun code candidates, unexplained runs) of the never-touched bytes of `classes`: the
    code from each target of a direct transfer of `starts` that decodes plausibly, with its
    sources, then the maximal runs of the rest, each with a hex preview."""
    left = classes == CLASSES.index("untouched")
    src, dst = transfers(mem, starts)
    into = left[dst]
    src, dst = src[into], dst[into]
    code = np.zeros(0x10000, bool)
    cands, dis = [], Disassembler(MPU(memory=mem.tolist()))
    for t in np.unique(dst).tolist():
        n, end, last = entries.decode(mem, t, left, starts)
        if end in entries.PLAUSIBLE:
            code[t : last + 1] = True
            names = [
                f"${s:04X} {dis.instruction_at(s)[1].upper()}"
                for s in np.unique(src[dst == t])
            ]
            cands.append({"run": [t, last], "from": names, "decoded": n, "end": end})
    rest = [
        {"run": [lo, hi], "bytes": mem[lo : min(hi + 1, lo + PREVIEW)].tobytes().hex()}
        for lo, hi in runs(left & ~code).tolist()
    ]
    return cands, rest


def _within(mask, spans):
    """{name: [first, last] runs of `mask`} inside each ``(name, lo, hi)`` of `spans` that
    has any."""
    out = {}
    for name, lo, hi in spans:
        inner = np.zeros(0x10000, bool)
        inner[lo:hi] = mask[lo:hi]
        if inner.any():
            out[name] = runs(inner).tolist()
    return out


def layout_check(classes, layout):
    """The layout's spans against `classes`: never-touched runs in its `code` range and each
    table, orderlist and pattern (`untouched`), init's instruction and data bytes in those
    (`init`), and play's song data and targets in `code` outside every one (`play`)."""
    tables = [
        (t["name"], t["address"], t["address"] + t["length"])
        for key in ("tables", "orderlists", "patterns")
        for t in layout.get(key, ())
    ]
    code = ("code", *layout["code"])
    named = np.zeros(0x10000, bool)
    for _, lo, hi in tables:
        named[lo:hi] = True
    k = [CLASSES.index(c) for c in ("init", "init_data", "target", "song", "untouched")]
    return {
        "untouched": _within(classes == k[4], [code, *tables]),
        "init": _within(np.isin(classes, k[:2]), tables),
        "play": _within(np.isin(classes, k[2:4]) & ~named, [code]),
    }


def report(psid, jobs=1, layout=None):
    """The JSON-ready ledger of `psid`: byte counts per class per song state and in union,
    its :func:`entries.found` entries and their runs, the union's fill runs, unrun code
    candidates and unexplained runs, with `layout` (gtpack's) :func:`layout_check`; only
    `uncertified` where play has no run."""
    try:
        w = walkback.walked(psid, jobs)
    except forced.Uncertified as e:
        return {"uncertified": str(e)}
    init = init_runs(psid, w.states)
    mem = np.frombuffer(w.states[0], np.uint8)
    _, union, ran = ledger(w, init)
    _, start, _, _ = sidtrace.psid_parts(psid)
    untouched = union == CLASSES.index("untouched")
    slots = entries.found(mem, w.span, (start, w.play), untouched, ran)
    called = entries.run(w, slots)
    each, union, ran = ledger(w, init, called.edges)
    out = {"states": [counts(c) for c in each], "union": counts(union), **w.hardware}
    if w.uncertified is not None:
        out["uncertified"] = w.uncertified
    stats = {s["slot"]: s for s in called.slots}
    out["entries"] = [s | stats.get(s["slot"], {}) for s in slots]
    filled = runs(union == CLASSES.index("fill")).tolist()
    out["fill"] = [[lo, hi, int(mem[lo])] for lo, hi in filled]
    out["candidates"], out["unexplained"] = left_over(union, mem, ran)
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


def lines(r):
    """The printed lines of report `r` of a tune with a ledger."""
    heads = [c.replace("init_", "i_") for c in CLASSES]
    out = ["  state " + " ".join(f"{c:>10}" for c in heads)]
    rows = [*enumerate(r["states"]), ("union", r["union"])]
    out += [
        f"  {k:>5} " + " ".join(f"{row[c]:>10}" for c in CLASSES) for k, row in rows
    ]
    out.append(
        f"  fill {len(r['fill'])}: "
        + " ".join(f"{_span(lo, hi)}=${v:02X}" for lo, hi, v in r["fill"])
    )
    out.append(f"  entries {len(r['entries'])}:")
    out += [
        f"    ${e['slot']:04X} JMP ${e['target']:04X} {e['kind']}"
        + (
            f": {e['calls']} calls kept, {len(e['ran'])} instructions, "
            f"{len(e['after'])} by play after; rejected "
            + (", ".join(f"{n} {why}" for why, n in e["rejected"].items()) or "none")
            if "calls" in e
            else ""
        )
        for e in r["entries"]
    ]
    out.append(f"  candidates {len(r['candidates'])}:")
    out += [
        f"    {_span(*c['run'])} from {', '.join(c['from'])}: "
        f"{c['decoded']} instructions, {c['end']}"
        for c in r["candidates"]
    ]
    out.append(f"  unexplained {len(r['unexplained'])}:")
    out += [f"    {_span(*u['run'])} {u['bytes']}" for u in r["unexplained"]]
    out += [
        f"  layout {key} in {name}: " + " ".join(_span(*g) for g in got)
        for key, spans in r.get("layout", {}).items()
        for name, got in spans.items()
    ]
    return out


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
        what = r.get("uncertified", f"certified, {forced.says_hardware(r)}")
        print(f"{pathlib.Path(name).stem}: {what}")
        if "union" in r:
            print("\n".join(lines(r)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
