"""The stages of sidlifter/hvsc_pair.py that run on one stack, imported in its workers alone."""

import contextlib
import hashlib
from itertools import islice
import json
from pathlib import Path
import time
import traceback

import numpy as np
from pypsid import SidFile
from vagrant_moses import memmap as mm
from vagrant_moses import sidhost
from vagrant_moses.machine import ACCESS_CHIPS

from sidlifter import (
    hvsc_discovery,
    hvsc_replay,
    lifterstamp,
    runscope,
    stages,
)

#: The chips a read of which answers by the time, not by what the program stored.
DEVICES = [ACCESS_CHIPS.index(c) for c in ("vic", "sid", "cia1", "cia2", "io1", "io2")]
#: The processor port's bit that maps the KERNAL from $E000 on, in an access's mapping.
HIRAM = 2
#: The interrupt latches: what a handler reads to acknowledge the interrupt it is run by.
LATCHES = (mm.CIA1_BASE + 13, mm.CIA2_BASE + 13, mm.VIC_BASE + 25)
#: CPU accesses recorded between two looks at them: the machine makes one a cycle at most.
ACCESSES = 1 << 20
#: The exceptions of a refusal are the stack's own classes: any other is a fault of the lifter.
FAULTS = ("builtins", "subprocess", "json", "numpy", "pyo3_runtime")


def identity(_):
    """``(digest, lines)`` of the packages and tools the worker imports, the paths they are at
    left out of the digest."""
    lines = lifterstamp.identity()
    kept = [line.split()[::3] for line in lines.splitlines()]
    tools = {
        str(p.relative_to(at)): hashlib.sha256(p.read_bytes()).hexdigest()
        for at in (Path(__file__).parent, Path(hvsc_discovery.__file__).parent)
        for p in sorted(at.rglob("*.py"))
        if p.name != "hvsc_pair.py"
    }
    return hashlib.sha256(json.dumps([kept, tools]).encode()).hexdigest(), lines


def order(item):
    """The first `count` digests of the catalog's player-balanced order from `start`."""
    files = json.loads(Path(item["catalog"]).read_text(encoding="utf-8"))["files"]
    keys = hvsc_discovery.sample(files, item["seed"])
    return [(k, files[k]) for k in islice(keys, item["start"], item["stop"])]


def _loads(host, driver, seconds):
    """The device addresses the tune on `host` loads within `seconds` of machine time, by
    address the loads' count: those of the `driver`'s addresses, the KERNAL's and throw-away
    reads are not its."""
    machine = host.machine
    end = machine.cycle + int(seconds * host.clock_hz)
    found = np.zeros(0x10000, np.int64)
    machine.access_arm(ACCESSES)
    while machine.cycle < end and not host.jammed:
        machine.run(min(machine.cycle + ACCESSES, end), boundary=True)
        for chip in host.chips:
            chip.drain_writes()
        rows, lost = machine.access_array()
        if lost:
            raise RuntimeError(f"{lost} accesses lost")
        rows = rows[np.isin(rows["chip"], DEVICES) & ~rows["write"].astype(bool)]
        rows = rows[~rows["dummy"].astype(bool) & (rows["op"] < 256)]
        pc = rows["pc"]
        own = (pc < driver.start) | (pc >= driver.stop)
        own &= (pc < mm.KERNAL_BASE) | (rows["mapping"] & HIRAM == 0)
        np.add.at(found, rows["addr"][own], 1)
    return {int(a): int(found[a]) for a in np.flatnonzero(found)}


def loads(item):
    """The device addresses the original loads in each song, over `seconds` of machine time;
    `aside` whether the tune is one that reads hardware: any of them, or of a tune run from
    its interrupts, any but the latches its handler acknowledges."""
    data = (Path(item["root"]) / item["row"]["path"]).read_bytes()
    tune = SidFile.parse(data)
    head = tune.header
    code, _, base = sidhost.driver(head, len(tune.image))
    songs, aside = {}, False
    for song in range(head.songs):
        host = sidhost.InterruptHost(head, tune.image, song)
        got = _loads(host, range(base, base + len(code)), item["seconds"])
        if got:
            songs[song] = {f"${a:04X}": n for a, n in got.items()}
        aside |= any(head.play_address or a not in LATCHES for a in got)
        if aside:
            break
    return {"aside": aside, "songs": songs}


def _failure(error):
    kind = "error" if type(error).__module__.split(".")[0] in FAULTS else "refused"
    text = hvsc_discovery.failure(error) or str(error)
    frame = traceback.extract_tb(error.__traceback__)[-1]
    at = f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
    return {
        "outcome": kind,
        "type": type(error).__name__,
        "detail": text[-300:],
        "at": at,
    }


def lift(item):
    """One tune lifted into its directory: its duration, C size and scope, or its refusal."""
    root, dest, row = Path(item["root"]), Path(item["dest"]), item["row"]
    scope = runscope.Asked(runscope.LENGTH, None, root, item["limit"])
    start = time.monotonic()
    try:
        dest.mkdir(parents=True, exist_ok=True)
        with (dest / "lift.log").open("w", encoding="utf-8") as log:
            with contextlib.redirect_stderr(log):
                info = hvsc_discovery.write(root, dest, row, scope)
    except BaseException as error:  # pylint: disable=broad-exception-caught
        return {**_failure(error), "seconds": round(time.monotonic() - start, 2)}
    return {
        "outcome": "lifted",
        "seconds": round(time.monotonic() - start, 2),
        "bytes": sum(p.stat().st_size for p in dest.rglob(stages.C)),
        "interrupt": "cycles" in info,
        "scope": info["scope"],
    }


def replay(item):
    """One lift's C compiled and run against the original's SID writes."""
    start = time.monotonic()
    row = {**item["row"], **item["lift"]}
    try:
        got = hvsc_replay.replay(
            Path(item["root"]), Path(item["dest"]), row, item["calls"]
        )
    except BaseException as error:  # pylint: disable=broad-exception-caught
        got = {**_failure(error), "outcome": "replay error"}
    return {**got, "seconds": round(time.monotonic() - start, 2)}


def warm(item):
    """Lift one tune, so that a timed lift finds its modules and compiled kernels loaded."""
    return lift(item)
