"""Proof that the PSID driver enters play alike at every call (docs/scope.md, *Entry registers*).

The driver's interrupt saves its idle loop's registers and flags above play's return address
and restores them after it, so a call that leaves that frame, the driver, its vector and what
raises its interrupts alone is followed by one entered as it was. The certified facts of the
calls show whether one may do otherwise.
"""

from collections import defaultdict

from deity_informant_6502 import isa
from jennings_handler.psid import LEAST_CALLS
import numpy as np
from pysidtracker.image import SidImage
from pysidtracker.psid import driver_call, driver_span, entry_run
from vagrant_moses import memmap

#: What tells play where its stack is or moves it there, or lets an interrupt into play.
OPEN = frozenset(("TSX", "TXS", "CLI", "RTI", "BRK"))
#: What the instructions that push or pull add to SP.
MOVES = {"PHA": -1, "PHP": -1, "JSR": -2, "PLA": 1, "PLP": 1, "RTS": 2}
#: The interrupts' vectors in RAM.
VECTORS = range(0x314, 0x31A)
#: Of the VIC-II's registers, mirrored through its page, those its raster interrupt is set by.
RASTER = (0x11, 0x12, 0x19, 0x1A)
#: The most bytes one instruction pushes.
PUSHED = 3
#: How far below its driver's `JSR play` the driver's interrupt job starts.
JOB = 10


def _masked(ranges):
    out = np.zeros(0x10000, bool)
    for r in ranges:
        out[r.start : r.stop : r.step] = True
    return out


#: What no call may load or store: the stack by address and the timers' chips.
TOUCHED = _masked(
    (range(0x100, 0x200), range(memmap.CIA1_BASE, memmap.CIA2_BASE + 256))
)
#: What none may store: the port's directions, the vectors and the raster interrupt's registers.
STORED = _masked(
    (
        range(1),
        VECTORS,
        *(range(memmap.VIC_BASE + r, memmap.SID_BASE, 0x40) for r in RASTER),
    )
)


def _flags(facts, names):
    """Whether every `PLP` of `facts`, whose instructions are `names` ``{pc: mnemonics}``, pulls
    what a `PHP` of the same call pushed, by the transfers to it."""
    before = defaultdict(list)
    for p, q in facts.edges:
        before[q].append(p)
    todo = [
        (q, h, h + 1)
        for q, held in names.items()
        if "PLP" in held
        for h in facts.heights[q]
    ]
    seen = set(todo)
    while todo:
        q, h, slot = todo.pop()
        came = [
            (p, h - MOVES.get(n, 0), n)
            for p in before[q]
            for n in names.get(p, ())
            if h - MOVES.get(n, 0) in facts.heights[p]
        ]
        if not came:
            return False
        for p, sp, name in came:
            if h < slot <= sp:
                if name != "PHP":
                    return False
            elif (p, sp, slot) not in seen:
                seen.add((p, sp, slot))
                todo.append((p, sp, slot))
    return True


def depth(facts, states, own=()):
    """The most bytes a call of `facts` from `states` holds on the stack below its return
    address, None where one may reach past it or change how the driver goes on; the bytes `own`
    are the entry stub's, whose opcodes are known. Flags pulled as play pushed them mask
    interrupts, as those the driver enters it with do."""
    if facts.heights is None:
        return None
    names = {
        q: {
            isa.OPCODES[op][0]
            for op in {s.memory[q] for s in states}.union(facts.fetches.get(q, ()))
        }
        for q in facts.executed.difference(own)
    }
    if any(held & OPEN for held in names.values()) or not _flags(facts, names):
        return None
    for (_, store), at in facts.accesses.items():
        at = list(at)
        if TOUCHED[at].any() or store and STORED[at].any():
            return None
    heights = frozenset().union(*facts.heights.values())
    return None if max(heights) > 0 else PUSHED - min(heights)


def alike(psid, song, facts, room):
    """Whether every call `facts` hold of 0-based `song` is entered as its first are, which
    hold `room` bytes of stack (`depth`)."""
    if room is None:
        return False
    image = SidImage.from_bytes(psid)
    span, job = driver_span(image), driver_call(image) - JOB
    if any(s and not a.isdisjoint(span) for (_, s), a in facts.accesses.items()):
        return False
    regs, machine = entry_run(image, song, LEAST_CALLS)
    vector = bytes(machine.ram[VECTORS.start : VECTORS.start + 2])
    return (
        len(regs) == LEAST_CALLS
        and vector == job.to_bytes(2, "little")
        and not machine.cia2.icr_mask
        and machine.mpu.sp >= room
    )
