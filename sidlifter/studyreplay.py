"""Replay one trusted lift snapshot against the unmodified original SID."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

from sidlifter import (
    eventlog,
    sidtrace,
    stages,
)

ROOT = Path(__file__).resolve().parents[1]


def check(path, sid, calls):
    """Compare SID register, value and play call for each write, including init."""
    data = sid.read_bytes()
    snap = stages.Snapshot(path)
    stamp = snap.json(stages.STAMP, {})
    if hashlib.sha256(data).hexdigest() != stamp.get("sid", path.name):
        raise ValueError("SID identity mismatch")
    song = stamp.get("song")
    if song is None:
        song = sidtrace.default_song(data)
    if calls <= 0:
        raise ValueError("positive play count required")
    ref, io, _, mask = eventlog.reference(data, calls, song, np.zeros(65536, bool))
    with tempfile.TemporaryDirectory() as tmp:
        player = eventlog.Player(path / stages.C, tmp, mask, driver=True)
        try:
            rec = player.run(song, calls, io)
        except AssertionError as exc:
            call, trapped, trap = str(exc).partition(": trap ")
            call = call.removeprefix("call ")
            if not (trapped and call.isdecimal() and trap.isdecimal()):
                raise
            return {
                "status": "trap",
                "song": song,
                "frame": int(call),
                "trap": int(trap),
                "site": snap.info.get("trap_info", {}).get(trap),
            }
    got = eventlog.Log(rec, player.sites, player.origins).sid()
    return compare(song, calls, got, eventlog.flat(ref))


def compare(song, calls, got, expected):
    """Locate the first differing write or unequal stream boundary."""
    result = {"song": song, "calls": calls, "writes": len(got)}
    if np.array_equal(got, expected):
        return {"status": "ok", **result}
    common = min(len(got), len(expected))
    diff = np.flatnonzero(np.any(got[:common] != expected[:common], axis=1))
    index = int(diff[0]) if diff.size else common
    return {
        "status": "mismatch",
        **result,
        "index": index,
        "expected": expected[index : index + 1].tolist(),
        "actual": got[index : index + 1].tolist(),
    }


def replay(path, sid, calls):
    """Bound native execution and keep crashes separate from explicit deoptimizations."""
    files = [Path(p).resolve() for p in (path, sid)]
    try:
        proc = subprocess.run(
            [sys.executable, "-E", "-m", "sidlifter.studyreplay", *files, str(calls)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return {"status": "error", "detail": "replay timeout"}
    if proc.returncode:
        return {
            "status": "error",
            "detail": proc.stderr.strip().split("\n")[-1] or f"exit {proc.returncode}",
        }
    return json.loads(proc.stdout)


if __name__ == "__main__":
    print(json.dumps(check(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))))
