"""Replay the successful lifts of an hvsc_batch run against their SIDs, without lifting again.

A play lift (one for each player of the tune) is linked with the C64 driver, once per song
with that song's start state, and
its SID writes compared with the original's under the lift's overrun rule (sidtrace.compare),
which has to leave the original's own writes as they are; an interrupt lift runs in step with
the original CPU (recovery.irqrun).
OUT/replay.json holds a row per lift, its outcome that of the first song that fails.
"""

import argparse
from collections import Counter
from itertools import islice
import json
import multiprocessing
from pathlib import Path
import shutil
import subprocess
import tempfile

from pebble import ProcessPool
from pypsid import parse_sid_header
from pysidtracker.reglog import first_divergence

from sidlifter import (
    sidtrace,
    stages,
    transliterate,
    wpcorpus,
)
from sidlifter.recovery import c64run, irqrun

OK = "ok"
#: The lift matches an original its overrun rule makes play something else.
RULE = "overrun rule changes the original"


def trapped(info, key):
    """The outcome of trap `key` of a lift's `info`, loaded or just made (its keys text or
    integers): the kind and the instruction of its first guard, or the kind of a trap
    the runtime's helpers take."""
    static, runtime = (
        {int(k): v for k, v in (info.get(name) or {}).items()}
        for name in ("trap_info", "runtime_traps")
    )
    if key in static:
        trap = static[key]
        at = next((g["at"] for g in trap.get("guards", ())), trap["pc"])
        return {"outcome": f"trap {trap['kind']}", "at": f"${at:04x}"}
    return {"outcome": f"trap {runtime.get(key, 'unknown')}"}


def _stopped(message, info):
    """The outcome a run's error `message` states, else None."""
    stop = c64run.stopped(message)
    if not stop:
        return None
    call, reason, trap = stop
    guarded = reason == "jam" and trap is not None
    return {"outcome": reason, "call": call} | (trapped(info, trap) if guarded else {})


def compared(source, psid, song, calls, info):
    """The outcome of `calls` calls of 0-based `song`, built with its own start state."""
    with tempfile.TemporaryDirectory() as scratch:
        shutil.copy(source / stages.C, scratch)
        head = info["headers"][song]
        (Path(scratch) / stages.HEADER).write_text(head, encoding="utf-8")
        made = c64run.build(Path(scratch) / stages.C, scratch)
        if "prg" not in made:
            return {"outcome": made["cause"]}
        try:
            _, writes, bad = sidtrace.compare(
                psid,
                str(made["prg"]),
                calls,
                song,
                info.get("overruns", ()),
                dropped=info.get("reads", {}).get("dropped", ()),
            )
        except AssertionError as error:
            row = _stopped(str(error), info)
            if not row:
                raise
            return row
    if bad:
        call, index, want, got = bad
        first = {"call": call, "index": index, "want": want, "got": got}
        return {"outcome": "writes differ", **first, "writes": writes}
    if info.get("overruns", ()):
        bad = first_divergence(
            sidtrace.reference(psid, calls, song=song),
            sidtrace.reference(psid, calls, info.get("overruns", ()), song=song),
        )
        if bad:
            return {"outcome": RULE, "call": bad[0], "writes": writes}
    return {"outcome": OK, "calls": calls, "writes": writes}


def players(source, psid):
    """``(directory, info)`` of each player's lift in `source`, the start song's first."""
    others = [p.parent for p in source.glob(f"song*/{stages.INFO}")]
    others.sort(key=lambda p: int(p.name.removeprefix("song")))
    for path in [source, *others]:
        info = json.loads((path / stages.INFO).read_text(encoding="utf-8"))
        info["headers"] = {int(k): text for k, text in info["headers"].items()}
        if transliterate.ENTRIES[1] in info.get("status", ()):
            transliterate.play_header(info, psid)
        yield path, info


def play(source, psid, calls):
    """The outcome of the songs' plays, `calls` the count of each in the order of the lifts'
    headers (the start song first), and each song's own."""
    headed = [(k, *made) for made in players(source, psid) for k in made[1]["headers"]]
    songs = [
        {"song": k, **compared(path, psid, k, n, info)}
        for (k, path, info), n in zip(headed, calls, strict=True)
    ]
    outcome = next((x["outcome"] for x in songs if x["outcome"] != OK), OK)
    return {"outcome": outcome, "songs": songs}


def timed(source, sid):
    """The outcome of an interrupt lift's songs over the cycles it recorded of each."""
    cycles = irqrun.scope(source / stages.C)
    with tempfile.TemporaryDirectory() as scratch:
        got = irqrun.measure(source / stages.C, scratch, sid, cycles)
    if "stage" in got:
        return {"outcome": got["cause"], "detail": got["detail"][-300:]}
    return {"outcome": OK, "writes": got["events"]}


def replay(root, source, row, limit):
    """One lift's outcome, over each song's scope or `limit` calls."""
    sid = root / row["path"]
    if row["interrupt"]:
        return timed(source, sid)
    psid = sid.read_bytes()
    calls = row["scope"]["calls"] or [limit] * parse_sid_header(psid).songs
    return play(source, psid, [min(n, limit) for n in calls])


def main(argv=None):
    """Replay the lifts in sample order and count the outcomes by route."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="HVSC C64Music")
    ap.add_argument("run", type=Path, help="hvsc_batch output directory")
    ap.add_argument("--out", type=Path, help="default RUN/replay.json")
    ap.add_argument("--sample", type=int, help="the first N lifts (default all)")
    ap.add_argument(
        "--limit", type=int, default=3000, help="play calls of a song at most"
    )
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=120, help="seconds per song")
    args = ap.parse_args(argv)
    sample = json.loads((args.run / "sample.json").read_text(encoding="utf-8"))
    lifted = (
        (key, row) for key, row in sample["selected"].items() if "failure" not in row
    )
    jobs = [
        (args.root, args.run / key, row, args.limit)
        for key, row in islice(lifted, args.sample)
    ]
    rows = {}

    def record(job, result):
        _, source, row, _ = job
        if not isinstance(result, dict):
            if isinstance(result, subprocess.CalledProcessError):
                result = result.stderr or result
            result = {"outcome": "timeout" if result is None else repr(result)[:300]}
        rows[source.name] = {
            **result,
            "interrupt": row["interrupt"],
            "path": row["path"],
        }

    with ProcessPool(
        max_workers=args.jobs, context=multiprocessing.get_context("forkserver")
    ) as pool:
        limits = [
            args.timeout * len(row["scope"]["calls"] or [0]) for _, _, row, _ in jobs
        ]
        wpcorpus.pool_map(pool, replay, jobs, limits, "replay", record)
    out = args.out or args.run / "replay.json"
    out.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    counts = Counter((row["interrupt"], row["outcome"]) for row in rows.values())
    for (interrupt, outcome), count in counts.most_common():
        print(count, "interrupt" if interrupt else "play", outcome)
    return int(any(row["outcome"] != OK for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
