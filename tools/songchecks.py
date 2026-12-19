"""The checks of generated songs: run facts against brute force, coverage against songs.

Check A takes play's run facts from each song state and runs the plain orbit over the same
calls; check B compares the code the real songs of one playroutine run with what play's
certified and synthetic facts (awhbitahl ``synth``) reach from one plain song; `certify`
times the facts by size class (docs/gensongs.md).
"""

import contextlib
from multiprocessing import get_context
import json
import os
import signal
import statistics
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
from awhbitahl import components as C
from awhbitahl import memo, runfacts, synth
from tqdm import tqdm

import gtpack
import ledger
import liftcheck
import runscope
import sidtrace
import transliterate

#: The forms of a state with no facts within its limit.
WITHOUT = ("timeout", "refused")
#: The CPU seconds certify may take, by size class.
SECONDS = {"tiny": 120, "small": 180, "medium": 300, "large": 300}
#: The calls the plain orbit may run, by size class.
ORBIT = {"tiny": 200_000, "small": 1_000_000, "medium": 2_000_000, "large": 2_000_000}
#: The access and edge keys a finding lists of each difference at most.
SHOWN = 64


@contextlib.contextmanager
def cpu_limit(seconds):
    """Raise TimeoutError in the block once this process has used `seconds` of CPU."""

    def expire(*_):
        raise TimeoutError(f"{seconds} CPU seconds")

    old = signal.signal(signal.SIGPROF, expire)
    signal.setitimer(signal.ITIMER_PROF, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.signal(signal.SIGPROF, old)


def given(calls, states=1):
    """The scope of `calls` calls played from each of `states` states, every call for
    None: a generated song has no documented length."""
    return runscope.held(runscope.Asked(runscope.FOREVER, calls), [None] * states)


def certify(state, play, seconds, calls=None):
    """(record, facts or None) of play's run facts from `state` within `seconds` CPU
    seconds: of `calls` calls played, or of every call (None)."""
    scope = given(calls)
    out, facts = {"limit": seconds, "scope": scope.json()}, None
    start, cpu = time.time(), time.process_time()
    try:
        with cpu_limit(seconds):
            facts = runscope.certify([state], play, transliterate.VOLATILE, scope)
    except TimeoutError:
        out["form"] = "timeout"
    except runfacts.Unproven as e:
        out |= {"form": "refused", "reason": str(e)}
    out["seconds"] = round(time.time() - start, 3)
    out["cpu"] = round(time.process_time() - cpu, 3)
    if facts is None:
        return out | {"calls": None}, None
    rec = facts.certificates[0]
    out |= {name: rec[name] for name in ("calls", "exact") if name in rec}
    out["form"] = rec.get("form", "?")
    out["verified"] = bool(rec["ok"]) and not rec["assumed"]
    return out, facts


def orbit(state, play, limit):
    """(end, calls, access keys, edge keys, seconds) of play's plain orbit from `state`
    within `limit` calls: the state every byte outside the volatile ranges and the
    registers a call hands the next."""
    start = time.time()
    spans = [range(lo, hi) for lo, hi in transliterate.VOLATILE]
    end, states, acc, edges, _ = memo.orbit(
        C.machine(state),
        play,
        0,
        sidtrace.MAX_CYCLES,
        limit,
        cells=memo.state_cells(volatile=spans),
        volatile=spans,
    )
    calls = states - (end == "open")
    acc, edges = np.asarray(acc, np.int64), np.asarray(edges, np.int64)
    return end, calls, acc, edges, time.time() - start


def _keys(keys, access):
    """Readable `keys`: ``[pc, "load"|"store", addr]`` or ``[pc, next]``."""
    keys = np.asarray(sorted(keys), np.int64)[:SHOWN]
    if access:
        kinds = np.where(keys >> 16 & 1, "store", "load")
        return [[int(k >> 17), str(s), int(k & 0xFFFF)] for k, s in zip(keys, kinds)]
    return [[int(k >> 16), int(k & 0xFFFF)] for k in keys]


def compare(facts, acc, edges):
    """{name: keys} of the accesses and edges the `facts` and the orbit do not share."""
    mine = (
        {
            pc << 17 | bool(store) << 16 | a
            for (pc, store), addrs in facts.accesses.items()
            for a in addrs
        },
        {a << 16 | b for a, b in facts.edges},
    )
    theirs = (set(acc.tolist()), set(edges.tolist()))
    return {
        "orbit_accesses": _keys(theirs[0] - mine[0], True),
        "orbit_edges": _keys(theirs[1] - mine[1], False),
        "certificate_accesses": _keys(mine[0] - theirs[0], True),
        "certificate_edges": _keys(mine[1] - theirs[1], False),
    }


def check_a(path, size, calls=None):
    """Check A of the PSID at `path`: per song state, its run facts (of `calls` calls, or
    of every call), the plain orbit over those calls (to closure within the size class's
    for every call), and whether the two hold the same accesses and edges."""
    play, states = liftcheck.song_states(path.read_bytes())
    out = []
    for k, state in enumerate(states):
        rec, facts = certify(state, play, SECONDS[size], calls)
        end, ran, acc, edges, secs = orbit(state, play, calls or ORBIT[size])
        rec |= {"state": k, "orbit": end, "orbit_calls": int(ran)}
        rec["orbit_seconds"] = round(secs, 3)
        if facts is not None:
            diff = compare(facts, acc, edges)
            rec["equal"] = not any(diff.values())
            if not rec["equal"]:
                rec["diff"] = diff
        out.append(rec)
    return out


def certify_only(path, size, calls=None):
    """The certify records of every song state of the PSID at `path`."""
    play, states = liftcheck.song_states(path.read_bytes())
    return [
        certify(s, play, SECONDS[size], calls)[0] | {"state": k}
        for k, s in enumerate(states)
    ]


#: The thread count each numeric library gets in a pool worker.
THREADS = dict.fromkeys(
    ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"), "2"
)


def _worker():
    """Pool worker setup: the numeric libraries' threads."""
    os.environ.update(THREADS)


def run(job, songs, directory, jobs, *args):
    """{name: job(path, size, *args)} over the manifest `songs` in `directory`, in a pool
    of `jobs` processes."""
    out = {}
    with ProcessPoolExecutor(jobs, get_context("spawn"), _worker) as pool:
        futures = {
            pool.submit(job, directory / f"{s['name']}.sid", s["size"], *args): s[
                "name"
            ]
            for s in songs
        }
        for f in tqdm(as_completed(futures), total=len(futures), desc=job.__name__):
            out[futures[f]] = f.result()
    return dict(sorted(out.items()))


def load():
    """The host's load averages."""
    return [round(x, 2) for x in os.getloadavg()]


def summary_a(results, songs):
    """The JSON-ready summary of check A `results` ({name: records})."""
    seeds = {s["name"]: [s["seed"], s["index"]] for s in songs}
    states = [(n, r) for n, rs in results.items() for r in rs]
    unequal = [n for n, r in states if r.get("equal") is False]
    return {
        "songs": len(results),
        "states": len(states),
        "certified": sum("equal" in r for _, r in states),
        "equal": sum(r.get("equal") is True for _, r in states),
        "unequal": [{"song": n, "seed": seeds[n]} for n in sorted(set(unequal))],
        "unverified": sorted({n for n, r in states if r.get("verified") is False}),
        "forms": ledger.tally(r["form"] for _, r in states),
        "orbits": ledger.tally(r["orbit"] for _, r in states),
        "not_certified": _uncertified(states, seeds),
    }


def _uncertified(states, seeds):
    """The song states with no facts within their limit, with their seeds."""
    return [
        {"song": n, "state": r["state"], "seed": seeds[n], "form": r["form"]}
        | {"limit": r["limit"]}
        for n, r in states
        if r["form"] in WITHOUT
    ]


def timing(results, songs):
    """Per size class: states, forms, and calls and seconds (median, max) of the
    certificates over `results` ({name: certify records})."""
    size = {s["name"]: s["size"] for s in songs}
    seeds = {s["name"]: [s["seed"], s["index"]] for s in songs}
    out = {}
    for cls, most in SECONDS.items():
        states = [(n, r) for n, rs in results.items() if size[n] == cls for r in rs]
        if not states:
            continue
        done = [r for _, r in states if r["form"] not in WITHOUT]
        calls = [r["calls"] for r in done]
        secs = [r["seconds"] for r in done]
        out[cls] = {
            "states": len(states),
            "forms": ledger.tally(r["form"] for _, r in states),
            "calls": _spread(calls),
            "seconds": _spread(secs),
            "cpu": _spread([r["cpu"] for r in done]),
            "limit": most,
            "not_certified": _uncertified(states, seeds),
        }
    return out


def _spread(values):
    """[median, max] of `values`, None for none."""
    return [statistics.median(values), max(values)] if values else None


def song_code(path, size):
    """(instruction addresses ascending, closed) the plain orbits of every state of the
    PSID at `path` run."""
    play, states = liftcheck.song_states(path.read_bytes())
    pcs, closed = np.zeros(0, np.int64), True
    for state in states:
        end, _, _, edges, _ = orbit(state, play, ORBIT[size])
        pcs = np.union1d(pcs, np.concatenate([edges >> 16, edges & 0xFFFF]))
        closed &= end == "closed"
    return pcs.tolist(), bool(closed)


def tools_code(psid, calls=None):
    """({stage: instruction addresses} play of `psid` runs: certified (over `calls` calls
    from each state, or every call), and with synthetic facts; synth's report)."""
    play, states = liftcheck.song_states(psid)
    scope = given(calls, len(states))
    facts = runscope.certify(states, play, transliterate.VOLATILE, scope)
    got = synth.synth(states, play, transliterate.VOLATILE, facts)
    return {
        "certified": sorted(facts.executed),
        "synthetic": sorted(set(facts.executed) | set(got.facts.executed)),
    }, synth.report(got)


def labelled(addrs, symbols, code):
    """`addrs` as ``[address, "label+offset"]`` by the nearest playroutine label below."""
    lo, hi = code
    marks = sorted(
        (v, k)
        for k, v in symbols.items()
        if isinstance(v, int) and lo <= v < hi and k.islower()
    )
    at = np.asarray([v for v, _ in marks], np.int64)
    out = []
    for a in addrs:
        i = int(np.searchsorted(at, a, "right")) - 1
        name = f"{marks[i][1]}+{a - marks[i][0]}" if i >= 0 else "?"
        out.append([int(a), name])
    return out


def check_b(directory, songs, jobs, packed, calls=None):
    """Check B over the full-build sweep `songs` in `directory`: the instructions all of
    them run against those play's certified (over `calls` calls, or every call) and
    synthetic facts from the first (plain) one reach; `packed` the plain song's
    pygoattracker pack.Packed, for labels."""
    runs = run(song_code, songs, directory, jobs)
    union = sorted({pc for pcs, _ in runs.values() for pc in pcs})
    plain = (directory / f"{songs[0]['name']}.sid").read_bytes()
    stages, synthetic = tools_code(plain, calls)
    found, ran = set(stages["synthetic"]), set(union)
    return {
        "plain": songs[0]["name"],
        "songs": len(songs),
        "closed": sum(c for _, c in runs.values()),
        "instructions": {k: len(v) for k, v in stages.items()} | {"union": len(union)},
        "tools_only": labelled(
            sorted(found - ran), gtpack.symbols(packed), packed.code
        ),
        "songs_only": labelled(
            sorted(ran - found), gtpack.symbols(packed), packed.code
        ),
        "synth": synthetic,
    }


def write_json(path, data):
    """Write `data` as JSON to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1), "utf-8")
