"""Replay the successful lifts of an hvsc_batch run against their SIDs, without lifting again.

A play lift is linked with the C64 driver and its start song's SID writes compared with the
original's under the lift's overrun rule (sidtrace.compare); an interrupt lift runs in step
with the original CPU (recovery.irqrun). OUT/replay.json holds a row per lift.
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

import sidtrace
import stages
import wpcorpus
from recovery import c64run, irqrun

OK = "ok"


def play(source, psid, calls):
    """The outcome of `calls` calls of the start song's play."""
    info = json.loads((source / stages.INFO).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as scratch:
        for name in (stages.C, stages.HEADER):
            shutil.copy(source / name, scratch)
        made = c64run.build(Path(scratch) / stages.C, scratch)
        if "prg" not in made:
            return {"outcome": made["cause"]}
        song = sidtrace.default_song(psid)
        try:
            _, writes, bad = sidtrace.compare(
                psid, str(made["prg"]), calls, song, info["overruns"]
            )
        except AssertionError as error:
            stop = c64run.STOP.fullmatch(str(error))
            if not stop:
                raise
            outcome = stop[2]
            if outcome == "jam" and stop[3]:
                outcome = f"trap {info['traps'].get(stop[3], ['unknown'])[0]}"
            return {"outcome": outcome, "call": int(stop[1])}
    if bad:
        return {"outcome": "writes differ", "call": bad[0], "writes": writes}
    return {"outcome": OK, "calls": calls, "writes": writes}


def timed(source, sid):
    """The outcome of the start song of an interrupt lift over the cycles it recorded."""
    song, cycles = min(irqrun.scope(source / stages.C).items(), key=lambda x: int(x[0]))
    with tempfile.TemporaryDirectory() as scratch:
        got = irqrun.measure(source / stages.C, scratch, sid, {song: cycles})
    if "stage" in got:
        return {"outcome": got["cause"], "detail": got["detail"][-300:]}
    return {"outcome": OK, "writes": got["events"]}


def replay(root, source, row, limit):
    """One lift's outcome, over its scope or `limit` calls."""
    sid = root / row["path"]
    if row["interrupt"]:
        return timed(source, sid)
    calls = (row["scope"]["calls"] or [limit])[0]
    return play(source, sid.read_bytes(), min(calls, limit))


def main(argv=None):
    """Replay the lifts in sample order and count the outcomes by route."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="HVSC C64Music")
    ap.add_argument("run", type=Path, help="hvsc_batch output directory")
    ap.add_argument("--out", type=Path, help="default RUN/replay.json")
    ap.add_argument("--sample", type=int, help="the first N lifts (default all)")
    ap.add_argument("--limit", type=int, default=3000, help="play calls at most")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=120)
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
        limits = [args.timeout] * len(jobs)
        wpcorpus.pool_map(pool, replay, jobs, limits, "replay", record)
    out = args.out or args.run / "replay.json"
    out.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    counts = Counter((row["interrupt"], row["outcome"]) for row in rows.values())
    for (interrupt, outcome), count in counts.most_common():
        print(count, "interrupt" if interrupt else "play", outcome)
    return int(any(row["outcome"] != OK for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
