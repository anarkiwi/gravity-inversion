"""Link a generated player with the C64 driver and run it under jennings."""

from functools import cache
import hashlib
from pathlib import Path
import re
import subprocess

import numpy as np

from sidlifter import (
    mos,
    sidtrace,
)
from sidlifter.mos import C64

DRIVER = C64 / "driver.c"
#: No global lies in the zero page: llvm-mos gives the address of one less a constant a zero
#: high byte, so the program reads the wrong page or fails to link.
LINK = ["-Wl,--threads=1", "-mlto-zp=0"]
DIAGNOSTIC = re.compile(r"(?:fatal )?error: (.*)")
QUOTED = re.compile(
    r"\S+\.o:\([^)]*\): |'[^']*'|\"[^\"]*\"|\b(?:0x)?[0-9a-fA-F]*\d[0-9a-fA-F]*\b"
)
STOP = re.compile(r"call (\d+): (\w+) at \$[0-9a-f]{4}(?: \(trap (\d+)\))?")


def failure(stage, detail):
    """Group a failure by its first diagnostic, names and numbers removed."""
    match = DIAGNOSTIC.search(detail)
    first = match[1] if match else (detail.strip().splitlines() or [""])[-1]
    return {
        "stage": stage,
        "cause": f"{stage}: {QUOTED.sub('_', first).strip()[:120]}",
        "detail": detail[-600:],
    }


@cache
def fixed_layout():
    """Command prefix that links without address-space randomization.

    The LTO link orders some of its work by address, so a randomized or
    threaded link of the same objects yields programs of different sizes.
    The prefix is empty where the host forbids changing the personality.
    """
    prefix = ["setarch", "-R"]
    probe = subprocess.run(prefix + ["true"], capture_output=True, check=False)
    return [] if probe.returncode else prefix


def build(source, directory):
    """Compile and link one translation unit into a PRG beside its ELF."""
    prg = Path(directory) / "lift.prg"
    source = Path(source).resolve()
    command = mos.command("-I", source.parent, "-I", C64)
    link = fixed_layout() + command + LINK
    for stage, arguments in (
        ("compile", command + ["-c", source, "-o", "lift.o"]),
        ("compile", command + ["-c", DRIVER, "-o", "driver.o"]),
        ("link", link + ["-o", prg.name, "lift.o", "driver.o"]),
    ):
        done = subprocess.run(
            arguments, capture_output=True, text=True, check=False, cwd=directory
        )
        if done.returncode:
            return failure(stage, done.stderr)
    return {"prg": prg, "bytes": prg.stat().st_size}


def run(prg, calls):
    """Per-call I/O writes and 6502 cycles of init and each play call."""
    writes = [[] for _ in range(calls + 1)]
    kept = []
    try:
        sidtrace.trace_prg(
            str(prg),
            calls,
            watch=lambda symbols: sidtrace.IO,
            on_watch=lambda call, addr, value: writes[call].append((addr, value)),
            observe=lambda mpu, symbols, log: kept.append(log),
        )
    except AssertionError as error:
        match = STOP.fullmatch(str(error))
        if not match:
            raise
        stop = {"stage": "run", "cause": "run: " + match[2], "detail": str(error)}
        if match[2] == "jam" and match[3]:
            stop.update(cause="run: trap", trap=int(match[3]))
        return stop
    log = kept[0]
    spent = np.diff(np.array([*log.starts, log.mpu.processorCycles], dtype=np.int64))
    return {
        "writes": writes,
        "calls": calls,
        "cycles": int(spent.sum()),
        "peak": int(spent[1:].max(initial=0)),
        "events": sum(map(len, writes)),
        "digest": hashlib.sha256(repr(writes).encode()).hexdigest(),
    }


def measure(source, directory, calls):
    """Build and run one arm: its size, cycles and writes, or its failure."""
    made = build(source, directory)
    if "prg" not in made:
        return made
    ran = run(made["prg"], calls)
    return ran if "stage" in ran else {**ran, "bytes": made["bytes"]}


def judge(original, reading):
    """Reasons a rebuilt reading copy fails to match or to perform as well."""
    if "stage" in reading:
        return [reading["cause"]]
    pairs = enumerate(zip(original["writes"], reading["writes"]))
    call = next((call for call, (a, b) in pairs if a != b), None)
    reasons = [] if call is None else [f"writes differ at call {call}"]
    return reasons + [
        f"{key} rose"
        for key in ("bytes", "cycles", "peak")
        if reading[key] > original[key]
    ]


def summary(arm):
    """An arm's result without its write log."""
    return {key: value for key, value in arm.items() if key != "writes"}
