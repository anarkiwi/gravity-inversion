"""Judge a lift of a tune against its hand rewrite.

liftcheck.py PSID OUT --hand DIR (--frames N | --hvsc ROOT [--times T]) [--tables T]:
unbounded accesses, unmirrored stores, gotos, -Werror, sidtrace under each one's overrun sites,
fcomplex and census of the play units, and play's orbit from each song's state against the lift's
bounds (each table read's object up to its last overrun entry) and deleted arms; ``--tables`` the
lift's table layout (sidlifter/transliterate.py ``tables_arg``).
"""

import argparse
import functools
import json
import os
import pathlib
import subprocess
import sys
import tomllib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np
from deity_informant_evidence import native
from deity_informant_evidence.facts import MAX_CYCLES
from deity_informant_6502 import isa
from deity_informant_analysis import masks
from tqdm import tqdm

from sidlifter import (
    accessors,
    fcomplex,
    sidtrace,
    transliterate,
)
from sidlifter.constructs import ROOT

#: The census measures virtuous-cycles.toml's readability metric combines:
#: {measure: {class: weight}}.
COMBINE = next(
    m["options"]["combine"]
    for m in tomllib.loads((ROOT / "virtuous-cycles.toml").read_text("utf-8"))["metric"]
    if m["name"] == "readability"
)
#: The measures in table order: (key, label).
MEASURES = (
    ("unbounded", "unbounded/checked"),
    ("noset", "unbounded/no set"),
    ("unmirrored", "unmirrored stores"),
    ("effects", "overruns on original"),
    ("orbit", "orbit"),
    ("goto", "gotos"),
    ("werror", "-Werror"),
    ("sidtrace", "sidtrace"),
    ("cognitive", "fcomplex cognitive"),
    *((k, f"census {k}") for k in COMBINE),
)
#: The suffixes of the units holding play: its entry's and the functions entries share.
PLAY = ("_play.c", "_shared.c")
#: The play calls the orbit check runs from each song's state at most.
ORBIT_CALLS = 20_000


def units(d):
    """The C units of the translation in `d`: its `units` list (resolved in `d` by name), or
    every `.c` there but the runtime's trap."""
    listed = d / "units"
    if listed.exists():
        return [d / pathlib.Path(n).name for n in listed.read_text("utf-8").split()]
    return sorted(p for p in d.glob("*.c") if p.name != "cgen_trap.c")


def play_units(paths):
    """The units of `paths` that hold play."""
    return [p for p in paths if p.name.endswith(PLAY)]


def census(paths, includes):
    """{class: count} summed over the census of `paths` (c-clearly), and the most lines
    and statements of one of their functions."""
    args = ["c-clearly", "census", "--json"]
    args += [x for d in includes for x in ("-I", str(d))]
    with accessors.counted(paths) as copies:
        r = subprocess.run(
            [*args, *map(str, copies)], capture_output=True, text=True, check=True
        )
    out = {}
    for v in json.loads(r.stdout).values():
        for k, n in v["counts"].items():
            out[k] = out.get(k, 0) + n
        for k in ("lines", "statements"):
            out[k] = max(out.get(k, 0), *v[k].values(), 0)
    return out


def replay(psid, prg, frames, sites, dropped=()):
    """`OK` or the first mismatch of `prg`'s SID accesses against `psid` under `sites`, but for
    the reads `dropped`."""
    song = sidtrace.default_song(psid)
    _, writes, bad = sidtrace.compare(
        psid, str(prg), frames, song, sites, dropped=dropped
    )
    if bad is None:
        return f"OK {frames} frames, {writes} accesses"
    return f"MISMATCH frame {bad[0]} write {bad[1]}"


def overrun_effects(d, psid, frames):
    """`OK` or the overrun sites of the translation in `d` whose rule replaces a read of its
    song data (`song_data.json`) when `psid` plays with no overrun rule (sidtrace.hidden).
    """
    d = pathlib.Path(d)
    ov = d / "overruns.json"
    sites = json.loads(ov.read_text("utf-8")) if ov.exists() else []
    data = d / "song_data.json"
    song_data = sidtrace.read_song_data(data if data.exists() else None)
    song = sidtrace.default_song(psid)
    bad = sidtrace.hidden(sites, sidtrace.effects(psid, frames, sites, song), song_data)
    if not bad:
        return "OK"
    first = min(f for _, f, _, _ in bad)
    return f"{len(bad)} sites from frame {first}: {_pcs(s['pc'] for s, *_ in bad)}"


def measure(d, psid, frames):
    """{measure: value} of the translation in directory `d` replayed against `psid`."""
    d = pathlib.Path(d)
    paths = units(d)
    out = {}
    try:
        prg = transliterate.compile_prg(paths, flags=("-Wall", "-Wextra", "-Werror"))
        out["werror"] = "clean"
    except subprocess.CalledProcessError:
        out["werror"] = "FAILS"
        prg = transliterate.compile_prg(paths)
    ov = d / "overruns.json"
    sites = json.loads(ov.read_text("utf-8")) if ov.exists() else ()
    reads = d / "reads.json"
    dropped = sidtrace.read_dropped(reads if reads.exists() else None)
    out["sidtrace"] = replay(psid, prg, frames, sites, dropped)
    play = play_units(paths)
    out["cognitive"] = fcomplex.score(play)["total"]["cognitive"]
    counts = census(play, [d, transliterate.DRIVER])
    out["goto"] = counts.get("goto", 0)
    for k, w in COMBINE.items():
        out.update({c: counts.get(c, 0) for c in w})
        out[k] = sum(n * out[c] for c, n in w.items())
    return out


def song_states(psid, songs=None):
    """(play's PC, the distinct states init leaves for `songs` of `psid`, default all) on the
    machine sidlifter/transliterate.py lifts from."""
    play = sidtrace.psid_parts(psid)[2]
    return play, sorted({s.memory for s in transliterate.song_states(psid, songs)})


def violations(accesses, succ, sites, tables, starts):
    """(PCs of `accesses` {(pc, store): addresses} outside every overrun site's hull and
    table extent their instruction has, PCs of `succ` {pc: successors} followed by a PC
    the lift has no instruction at)."""
    spans = {}
    for s in sites:
        spans.setdefault(s["pc"], []).append(s["addr"])
    for pc, lo, hi, *_ in tables:
        spans.setdefault(pc, []).append((lo, hi))
    out = set()
    for (pc, _), addrs in accesses.items():
        if pc in spans:
            a = np.asarray(addrs)[:, None]
            lo, hi = np.asarray(spans[pc]).T
            if not ((a >= lo) & (a <= hi)).any(axis=1).all():
                out.add(pc)
    lifted = set(starts)
    arms = {pc for pc, ss in succ.items() if not lifted.issuperset(ss)}
    return sorted(out), sorted(arms)


def data_accesses(accesses, image):
    """`accesses` {(pc, store): addresses} without each indirect instruction's reads of its
    zero-page pointer (jennings' orbit logs them beside its data accesses): an ``(zp),Y``
    load's two pointer bytes, a ``(zp,X)`` load's zero page."""
    out = {}
    for (pc, store), addrs in accesses.items():
        mode, zp = isa.mode(image[pc]), image[(pc + 1) & 0xFFFF]
        if not store and mode == "indy":
            addrs = [a for a in addrs if a not in (zp, (zp + 1) & 0xFF)]
        elif not store and mode == "indx":
            addrs = [a for a in addrs if a >= 0x100]
        if addrs:
            out[(pc, store)] = addrs
    return out


def _groups(keys):
    """``(distinct keys, [slice of each])`` of sorted `keys`."""
    start = np.flatnonzero(np.diff(keys, prepend=-1))
    return keys[start], [slice(a, b) for a, b in zip(start, [*start[1:], len(keys)])]


def orbit_remap(sites, vol):
    """deity_informant_evidence's Remap of the plain overrun rule of `sites`
    (``sidtrace.overrun_zeros``), an
    address of the volatile mask `vol` read as it stands; None where no site redirects.
    """
    at = {}
    for s in sites:
        t = sidtrace.overrun_zeros(s)
        t[vol] = -1
        if (t != -1).any():
            at[s["pc"]] = t.astype(np.int32)
    return native.Remap(at, sidtrace.POINTER_OPCODES) if at else None


def walk(image, pc, volatile, limit, sites=()):
    """``(how, frames, {(pc, store): sorted addresses}, {pc: sorted successors})`` of the
    calls of `pc` from RAM `image` under the overrun `sites` (deity_informant_evidence's
    ``MPU.orbit``, the
    state all memory outside `volatile`): up to the first repeated state (``"closed"``),
    `limit` calls (``"open"``) or the first call that loads a volatile address, jams, leaves
    its frame or runs past the cycle cap, that call included."""
    keep, vol = sidtrace.orbit_spans(volatile)
    how, frames, got, edges = native.mpu_of(bytes(image)).orbit(
        pc,
        0,
        MAX_CYCLES,
        limit,
        keep=keep,
        volatile=vol,
        remap=orbit_remap(sites, masks.mask(volatile, size=65536)),
    )
    got, edges = np.asarray(got, np.int64), np.asarray(edges, np.int64)
    out, succ = {}, {}
    for key, at in zip(*_groups(got >> 16)):
        out[(int(key) >> 1, bool(key & 1))] = (got[at] & 0xFFFF).tolist()
    for p, at in zip(*_groups(edges >> 16)):
        succ[int(p)] = (edges[at] & 0xFFFF).tolist()
    return how, frames, out, succ


def walks(states, play, sites, calls):
    """The orbit :func:`walk` of play at `play` from each of `states` under the overrun
    `sites`, at most `calls` calls each: one thread per state (the native core runs without
    the GIL)."""
    walk_ = functools.partial(
        walk,
        pc=play,
        volatile=transliterate.VOLATILE,
        limit=calls,
        sites=sites,
    )
    with ThreadPoolExecutor(min(len(states), os.cpu_count() or 1)) as pool:
        return list(
            tqdm(
                pool.map(walk_, states),
                total=len(states),
                desc="orbit",
                unit="song",
                leave=False,
                disable=None,
            )
        )


def check_orbit(d, psid, calls=ORBIT_CALLS):
    """`OK` and the calls play's orbits from the states of the songs lifted ran under `d`'s
    overrun sites, or the PCs whose accesses leave its bounds and the branches that take an
    arm it deleted."""
    d = pathlib.Path(d)
    sites = json.loads((d / "overruns.json").read_text("utf-8"))
    bounds = json.loads((d / "bounds.json").read_text("utf-8"))
    play, states = song_states(psid, bounds.get("songs"))
    bad, arms, ran, ends = set(), set(), 0, {}
    for how, n, got, succ in walks(states, play, sites, calls):
        got = data_accesses(got, states[0])
        b, a = violations(got, succ, sites, bounds["tables"], bounds["starts"])
        bad.update(b)
        arms.update(a)
        ran += n - (how == "open")
        ends[how] = ends.get(how, 0) + 1
    if bad or arms:
        return f"VIOLATED accesses {_pcs(bad)} arms {_pcs(arms)}"
    rest = ", ".join(f"{n} {how}" for how, n in sorted(ends.items()) if how != "closed")
    return f"OK {ran} calls" + (f" ({rest})" if rest else "")


def _pcs(pcs):
    """`pcs` as `$XXXX` joined by commas, `-` for none."""
    return ",".join(f"${x:04X}" for x in sorted(pcs)) or "-"


def extent_bounds(extents):
    """`[pc, lo, hi]` per table read of deity-informant's `info["extents"]`: the addresses its
    object holds, from its start up to its last overrun entry, inclusive."""
    out = []
    for o in (extents or {}).get("objects", []):
        hi = max([o["end"] - 1, *(e[1] for e in o.get("entries", []))])
        for t in o["tables"]:
            out += [[int(s[2:], 16), o["start"], hi] for s in t["sites"] if s[0] == "R"]
    return out


def lift(psid, out, tables=None):
    """Translate `psid` into directory `out` as sidlifter/transliterate.py does with `tables`
    (`transliterate.tables_arg`), its table layout in extents.json; the counts of unbounded
    accesses, all and those of no address set (the rest a memory-map check into a block), and
    of the stores of a mirrored cell the lift makes no mirror for, each None when the lifter
    does not report them."""
    out.mkdir(parents=True, exist_ok=True)
    header = "tune.h"
    c, h, info = transliterate.transliterate(
        psid, header, split=True, tables=tables, keep={}
    )
    paths = transliterate.write(out, c, h, header, info=info)
    (out / "units").write_text("".join(f"{p}\n" for p in paths), "utf-8")
    (out / "overruns.json").write_text(json.dumps(info.get("overruns", ())), "utf-8")
    (out / "song_data.json").write_text(json.dumps(info.get("song_data")), "utf-8")
    (out / "reads.json").write_text(
        json.dumps(info.get("reads", {"dropped": []})), "utf-8"
    )
    bounds = {"tables": extent_bounds(info.get("extents")), "starts": info["starts"]}
    bounds["songs"] = list(info["headers"])
    (out / "bounds.json").write_text(json.dumps(bounds), "utf-8")
    (out / "extents.json").write_text(json.dumps(info.get("extents")), "utf-8")
    found, bare = info.get("unbounded"), info.get("unmirrored")
    bare = None if bare is None else len(bare)
    if found is not None:
        (out / "unbounded.json").write_text(json.dumps(found), "utf-8")
    if found is None:
        return None, None, bare
    return len(found), sum(why == "no set" for _, why, *_ in found), bare


def cell(got, k):
    """Measure `k` of `got` as text, a combined measure's weighted components beside it."""
    v = str(got.get(k, "-"))
    if k not in COMBINE or k not in got:
        return v
    return f"{v} = " + " + ".join(f"{n}*{got[c]} {c}" for c, n in COMBINE[k].items())


def table(got, hand):
    """The rows of measures `got` beside `hand` as text."""
    w = max(len(label) for _, label in MEASURES)
    rows = [f"{'':{w}}  {'lift':<34}  hand"]
    rows += [
        f"{label:{w}}  {cell(got, k):<34}  {cell(hand, k)}" for k, label in MEASURES
    ]
    return "\n".join(rows)


def check(psid, out, frames, *, hand=None, tables=None, orbit_calls=ORBIT_CALLS):
    """``(lift, hand)`` measures: `psid` lifted with `tables` into `out` and measured with its
    orbit and overrun effects, beside the hand rewrite in directory `hand` (``{}`` without),
    in parallel."""
    progress = tqdm(total=4 if hand else 3, desc="liftcheck", unit="step", leave=False)
    with ProcessPoolExecutor(3) as pool:
        ref = pool.submit(measure, hand, psid, frames) if hand else None
        got = dict(zip(("unbounded", "noset", "unmirrored"), lift(psid, out, tables)))
        progress.update()
        orbit = pool.submit(check_orbit, out, psid, orbit_calls)
        effects = pool.submit(overrun_effects, out, psid, frames)
        got.update(measure(out, psid, frames))
        progress.update()
        got["orbit"] = orbit.result()
        got["effects"] = effects.result()
        progress.update()
        ref = (
            {"unbounded": 0, "noset": 0, "unmirrored": 0, **ref.result()} if ref else {}
        )
        progress.update(bool(hand))
    progress.close()
    return got, ref


def passed(got):
    """Whether lift measures `got` pass: sidtrace, orbit and overrun effects OK, -Werror
    clean, no unbounded access (a lifter that reports none fails) and no unmirrored store.
    """
    ok = all(got[k].startswith("OK") for k in ("sidtrace", "orbit", "effects"))
    clean = got["werror"] == "clean" and got["unbounded"] == 0 and not got["unmirrored"]
    return ok and clean


def main(argv=None):
    """CLI: lift, measure the lift and the hand rewrite in parallel, print the table."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psid", type=pathlib.Path)
    ap.add_argument("out", type=pathlib.Path, help="directory the lift is written to")
    ap.add_argument("--hand", type=pathlib.Path, help="the hand rewrite's directory")
    end = ap.add_mutually_exclusive_group(required=True)
    end.add_argument("--frames", type=int)
    end.add_argument("--hvsc", help="HVSC root: the song's length")
    ap.add_argument("--times", type=int, default=1, help="multiple of the length")
    ap.add_argument("--json", type=pathlib.Path, help="write both measures here")
    ap.add_argument(
        "--orbit-calls", type=int, default=ORBIT_CALLS, help="play calls per song state"
    )
    ap.add_argument(
        "--tables",
        type=transliterate.tables_arg,
        help="the table layout: detected (default), none, or a declared layout's JSON path",
    )
    args = ap.parse_args(argv)
    if args.json:
        args.json.unlink(missing_ok=True)
    psid = args.psid.read_bytes()
    song = sidtrace.default_song(psid)
    frames = args.frames or sidtrace.song_calls(psid, song, args.hvsc)
    frames *= args.times
    got, ref = check(
        psid,
        args.out,
        frames,
        hand=args.hand,
        tables=args.tables,
        orbit_calls=args.orbit_calls,
    )
    print(table(got, ref))
    if args.json:
        args.json.write_text(json.dumps({"lift": got, "hand": ref}), "utf-8")
    return 0 if passed(got) else 1


if __name__ == "__main__":
    sys.exit(main())
