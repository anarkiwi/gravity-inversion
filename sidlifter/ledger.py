"""Every byte of a tune's image accounted for, by what play's, its entries' and init's runs do.

ledger.py PSID... [--json PATH] [--layout JSON]: in union over the song states, each byte by the
first class that holds, from deity_informant_evidence's certified and synthetic facts and their
footprint; the
never-touched rest split into dejennings' unrun code and the unexplained (docs/ledger.md).
"""

import argparse
import json
import pathlib

import dejennings as dj
import numpy as np
from deity_informant_evidence import facts as F
from deity_informant_evidence import runfacts, synth
from deity_informant_analysis.masks import hull, runs as mask_runs
from deity_informant_analysis.flow.graph import instruction_bytes
from vagrant_moses.memmap import VOLATILE

from sidlifter import (
    entries,
    runscope,
    sidtrace,
    transliterate,
)

#: The byte classes, in the order a byte takes the first that holds.
CLASSES = (
    "certified",
    "synthetic",
    "entry",
    "state",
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
    on the machine sidlifter/transliterate.py lifts from."""
    traces = []
    boot = bytes(sidtrace.boot_ram(psid))
    got = transliterate.song_states(psid, trace=traces)
    index = {bytes(s): k for k, s in enumerate(states)}
    out = np.zeros((len(states), 4, 0x10000), bool)
    for state, (pcs, log) in zip(got, traces):
        k = index[state.memory]
        out[k, 0, pcs] = True
        out[k, 2 + (log >> 16 & 1), log & 0xFFFF] = True
    for k in out:
        k[1] = instruction_bytes(np.frombuffer(boot, np.uint8), k[0])
    return out


def classify(span, masks, mem):
    """uint8 [65536]: each byte of `span`'s :data:`CLASSES` index, :data:`OUTSIDE` beyond it;
    `masks` one bool [65536] per class before ``fill``, `mem` the image the fills are of.
    """
    out = np.full(0x10000, OUTSIDE, np.uint8)
    left = span.copy()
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
    got = [(lo, lo + n - 1) for lo, n in mask_runs(mask)]
    return np.asarray(got, np.int64).reshape(-1, 2)


def counts(classes):
    """{class: bytes} of `classes`, the image only."""
    n = np.bincount(classes[classes != OUTSIDE], minlength=len(CLASSES))
    return dict(zip(CLASSES, n.tolist()))


class Runs:  # pylint: disable=too-few-public-methods,too-many-instance-attributes
    """A tune's runs: play's certified `song` facts and its `synthetic` ones
    (deity_informant_evidence
    ``synth``), its entries' `slots` (:func:`entries.found`) and `called` (:func:`entries.run`),
    over `scope` (a :class:`runscope.Asked`; the :class:`runscope.Held` kept), the image
    `mem` and `span`, init's :func:`init_runs` `init` united over the states,
    `entry` init's address."""

    def __init__(self, psid, synthesize=True, scope=None):
        got = transliterate.song_states(psid)
        held = transliterate.play_scope(got, psid, scope=scope)
        states, self.scope = transliterate.distinct(got, held)
        play = sidtrace.psid_parts(psid)[2]
        self.mem = np.frombuffer(states[0], np.uint8)
        load, self.entry, _, body = sidtrace.psid_parts(psid)
        self.span = np.zeros(0x10000, bool)
        self.span[load : load + len(body)] = True
        self.song = runscope.certify(states, play, VOLATILE, self.scope)
        got = synth.synth(states, play, VOLATILE, self.song) if synthesize else None
        self.synthetic = None if got is None else got.facts
        self.sides = () if got is None else got.sides
        executed = set(self.song.executed)
        self.slots = entries.found(psid, executed)
        self.called = entries.run(states, self.slots, self.scope, executed)
        self.init = init_runs(psid, states).any(axis=0)
        self.play = play

    def code(self):
        """bool [65536] of the instruction bytes of the song facts, the synthetic ones and the
        entries' runs."""
        out = [F.footprint(self.song, self.mem)[2]]
        out.append(np.zeros(0x10000, bool))
        if self.synthetic is not None:
            out[1] = F.footprint(self.synthetic, self.mem)[2]
        out.append(np.zeros(0x10000, bool))
        for r in self.called.values():
            if "facts" in r:
                out[2] |= F.footprint(r["facts"], self.mem)[2]
        return out

    def classes(self):
        """uint8 [65536] of each image byte's class."""
        _, stored, _ = F.footprint(self.song, self.mem)
        data = F.song_data(self.song, self.mem)
        masks = [*self.code(), stored, data, self.init[1], self.init[3], self.init[2]]
        return classify(self.span, masks, self.mem)

    def executed(self):
        """The instruction starts every run executes."""
        out = set(self.song.executed)
        if self.synthetic is not None:
            out |= set(self.synthetic.executed)
        for r in self.called.values():
            out |= set(r.get("ran", ()))
        return out | set(np.flatnonzero(self.init[0]).tolist())


def left_over(classes, mem, runs_):
    """(unrun code candidates, unexplained runs) of the never-touched bytes of `classes`: the
    instructions dejennings decodes there from init, play and the entry slots with every run's
    executed code as its oracle, by run, then the maximal runs of the rest, with a hex preview.
    """
    left = classes == CLASSES.index("untouched")
    starts = {
        a: "entry" for a in (runs_.entry, runs_.play, *(s["slot"] for s in runs_.slots))
    }
    oracle = dj.Oracle(executed=frozenset(runs_.executed()))
    lst = dj.descend(mem, starts, oracle=oracle, inside=[hull(runs_.span)])
    code = lst.code_bytes() & left
    cands = [{"run": [lo, hi]} for lo, hi in runs(code).tolist()]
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
    (`init`), and play's song data in `code` outside every one (`play`)."""
    tables = [
        (t["name"], t["address"], t["address"] + t["length"])
        for key in ("tables", "orderlists", "patterns")
        for t in layout.get(key, ())
    ]
    code = ("code", *layout["code"])
    named = np.zeros(0x10000, bool)
    for _, lo, hi in tables:
        named[lo:hi] = True
    k = [CLASSES.index(c) for c in ("init", "init_data", "song", "untouched")]
    return {
        "untouched": _within(classes == k[3], [code, *tables]),
        "init": _within(np.isin(classes, k[:2]), tables),
        "play": _within((classes == k[2]) & ~named, [code]),
    }


def report(psid, layout=None, synthesize=True, scope=None):
    """The JSON-ready ledger of `psid`: byte counts per class in union over its song states,
    its :func:`entries.found` entries and their runs, the fill runs, unrun code candidates
    and unexplained runs, with `layout` (gtpack's) :func:`layout_check`; only `unproven`
    where play's facts are not certified."""
    try:
        r = Runs(psid, synthesize, scope)
    except runfacts.Unproven as e:
        return {"unproven": str(e)}
    union = r.classes()
    out = {"union": counts(union), "scope": r.scope.json()}
    out["sides"] = outcomes(r.sides)
    out["entries"] = [
        s
        | {
            k: (len(v) if k == "ran" else v)
            for k, v in r.called.get(s["slot"], {}).items()
            if k != "facts"
        }
        for s in r.slots
    ]
    out["fill"] = [
        [lo, hi, int(r.mem[lo])]
        for lo, hi in runs(union == CLASSES.index("fill")).tolist()
    ]
    out["candidates"], out["unexplained"] = left_over(union, r.mem, r)
    if layout is not None:
        out["layout"] = layout_check(union, layout)
    return out


def tally(items):
    """{item: times} of `items`, sorted by item."""
    out = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items()))


def outcomes(sides):
    """{outcome: sides} of synth's frontier `sides`."""
    return tally(s.outcome for s in sides)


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
    out = ["  " + " ".join(f"{c:>10}" for c in heads)]
    out.append("  " + " ".join(f"{r['union'][c]:>10}" for c in CLASSES))
    out.append(
        "  sides: " + (", ".join(f"{n} {k}" for k, n in r["sides"].items()) or "none")
    )
    out.append(
        f"  fill {len(r['fill'])}: "
        + " ".join(f"{_span(lo, hi)}=${v:02X}" for lo, hi, v in r["fill"])
    )
    out.append(f"  entries {len(r['entries'])}:")
    out += [
        f"    ${e['slot']:04X} JMP ${e['target']:04X} {e['kind']}"
        + (f": {e['ran']} instructions" if "ran" in e else "")
        + (f": unproven, {e['unproven']}" if "unproven" in e else "")
        for e in r["entries"]
    ]
    out.append(f"  candidates {len(r['candidates'])}:")
    out += [f"    {_span(*c['run'])}" for c in r["candidates"]]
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
    ap.add_argument("--no-synth", action="store_true", help="song facts only")
    runscope.arguments(ap)
    args = ap.parse_args(argv)
    out = {}
    for p in args.psid:
        lay = _layout(p, args.layout if len(args.psid) == 1 else None)
        out[str(p)] = report(
            p.read_bytes(), lay, not args.no_synth, runscope.asked(args)
        )
    if args.json:
        args.json.write_text(json.dumps(out, indent=1), "utf-8")
    for name, r in out.items():
        scope = f", scope {runscope.spell(r['scope'])}" if "scope" in r else ""
        print(f"{pathlib.Path(name).stem}: {r.get('unproven', 'certified')}{scope}")
        if "union" in r:
            print("\n".join(lines(r)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
