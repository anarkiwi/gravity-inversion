"""Link a generated player with the C64 driver and run it under jennings."""

from functools import cache
import hashlib
from pathlib import Path
import subprocess

from deity_informant.words import words
import numpy as np

from sidlifter import (
    mos,
    sidtrace,
)
from sidlifter.csyntax import HEX
from sidlifter.mos import C64

DRIVER = C64 / "driver.c"
#: No global lies in the zero page: llvm-mos gives the address of one less a constant a zero
#: high byte, so the program reads the wrong page or fails to link.
LINK = ["-Wl,--threads=1", "-mlto-zp=0"]


def stopped(text):
    """``(call, reason, trap or None)`` of ``call 3: jam at $1234 (trap 5)``, else None."""
    call, _, rest = text.removeprefix("call ").partition(": ")
    reason, at, place = rest.partition(" at $")
    trap = place.partition(" (trap ")[2].removesuffix(")")
    if not (at and text.startswith("call ") and call.isdecimal()):
        return None
    return int(call), reason, int(trap) if trap else None


def _numeric(word):
    digits = word.removeprefix("0x")
    return HEX.issuperset(digits) and any(c.isdecimal() for c in digits)


def _named(text):
    """``(start, end)`` of the first quoted text or object file's place, else the length twice."""
    spans = [(at, text.find(q, at + 1) + 1) for q in "'\"" if (at := text.find(q)) >= 0]
    place = text.find(".o:(")
    if place > 0 and not text[place - 1].isspace():
        end = text.find(")", place)
        name = text[:place].split()[-1]
        spans.append((place - len(name), (end + 3) * text.startswith("): ", end)))
    return min((s for s in spans if s[1]), default=(len(text),) * 2)


def _shape(text):
    """A diagnostic with its object files, quoted names and numbers as ``_``."""
    out = []
    while text:
        at, end = _named(text)
        out += ("_" if _numeric(word) else word for word in words(text[:at]))
        out.append("_" * (at < end))
        text = text[end:]
    return "".join(out)


def failure(stage, detail):
    """Group a failure by its first diagnostic, names and numbers removed."""
    first = detail.partition("error: ")[2].partition("\n")[0]
    if "error: " not in detail:
        first = (detail.strip().splitlines() or [""])[-1]
    return {
        "stage": stage,
        "cause": f"{stage}: {_shape(first).strip()[:120]}",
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
        stop = stopped(str(error))
        if not stop:
            raise
        _, reason, trap = stop
        stop = {"stage": "run", "cause": f"run: {reason}", "detail": str(error)}
        if reason == "jam" and trap is not None:
            stop.update(cause="run: trap", trap=trap)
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
