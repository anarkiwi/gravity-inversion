"""Device read effects and the generated driver interface."""

import pathlib

from vagrant_moses import memmap as mm

#: Unmirrored registers whose read changes device state: the VIC-II collision registers
#: (cleared, with their IRQ sources), each CIA's ICR (flags cleared, IRQ released) and TOD
#: tenths and hours (release and set the TOD read latch), and CIA 2's port B (pulses PC2
#: on the user port).
SENSITIVE_REGISTERS = frozenset(
    {mm.VIC_SPRITE_SPRITE, mm.VIC_SPRITE_DATA, mm.CIA2_BASE + mm.PRB}
    | {
        base + reg
        for base in (mm.CIA1_BASE, mm.CIA2_BASE)
        for reg in (mm.TOD_10THS, mm.TOD_HR, mm.ICR)
    }
)

#: SID registers whose read loads the SID's data-bus latch, which its write-only registers
#: read back.
SID_LATCH_REGISTERS = frozenset(range(mm.SID_POTX, mm.SID_ENV3 + 1))

#: Every I/O address whose throw-away read is observable: a mirror of a
#: :data:`SENSITIVE_REGISTERS` register, or of a :data:`SID_LATCH_REGISTERS` register whose
#: indexed fix-up access (the same address, or ``$100`` above it on a page cross) can leave
#: the register and so not reload the latch.
SENSITIVE = tuple(
    a
    for a in range(mm.IO_BASE, mm.IO_LAST + 1)
    if (r := mm.io_register(a)) in SENSITIVE_REGISTERS
    or (r in SID_LATCH_REGISTERS and mm.io_register(a + 0x100) != r)
)

ENTRIES = ("cgen_init", "cgen_play")

_HOST = """#include "driver.h"
#ifndef CGEN_HOST
uint8_t io_read(uint16_t a) { return *(volatile uint8_t *)a; }
void io_write(uint16_t a, uint8_t v) { *(volatile uint8_t *)a = v; }
#endif
void tune_init(uint8_t song) { %s }
void tune_play(void) {
#ifdef CGEN_PLAY_P
  cgen_play(0, CGEN_PLAY_P);
#else
  cgen_play(0);
#endif
}
"""

#: The C64 host (unless ``CGEN_HOST`` is defined) and the driver API, after the lift.
HOST = _HOST % "cgen_init(song);"

#: :data:`HOST` for a lift whose init is replayed (deity-informant's ``init=``): ``cgen_init``
#: takes nothing, the program being one song's.
HOST_REPLAYED = _HOST % "(void)song;\n  cgen_init();"


#: The C64 ``trap``, its own translation unit: it stores ``k`` in ``cgen_trap`` and jams the
#: 6510. The lift declares it a ``leaf``, which holds only when it is compiled apart.
TRAP = """#include <stdint.h>

volatile uint16_t cgen_trap;

__attribute__((noinline, noreturn)) void trap(uint16_t k) {
  cgen_trap = k;
  for (;;)
    __asm__ volatile(".byte 0x02");
}
"""

_UNROLL = ["#ifdef __mos__", "#pragma clang loop unroll(full)", "#endif"]


def _between(line, head, tail):
    """The number between ``head`` and ``tail`` when they make up the line, else None."""
    number = line.removeprefix(head).removesuffix(tail)
    return int(number) if number.isdecimal() and line == head + number + tail else None


def _sweep(lines, at):
    """``(first, last, step)`` of the loop of constant port writes at line ``at``: an
    address's assignment, then ``for (;;)``; else None."""
    name = lines[at].strip().partition(" ")[0]
    first = _between(lines[at], f"    {name} = ", "u;")
    if first is None or lines[at + 1] != "    for (;;) {":
        return None
    start = at = at + 2
    while _between(lines[at], f"        io_write({name}, ", "u);") is not None:
        at += 1
    test, leave, close, step, end = lines[at : at + 5]
    last = _between(test, f"        if (!({name} != ", "u)) {")
    step = _between(step, f"        {name} = {name} + ", "u;")
    left = (
        leave in ("            break;", "            return;") and close == "        }"
    )
    whole = at > start and left and end == "    }" and step in (1, 65535)
    return (first, last, step) if whole and last is not None else None


def _direct_io(lines):
    """Expose constant MOS port addresses for each sweep of one SID register bank."""
    out, padded = [], lines + [""] * 7
    for at, line in enumerate(lines):
        out.append(line)
        if not (found := _sweep(padded, at)):
            continue
        first, last, step = found
        bank = first // mm.SID_STRIDE == last // mm.SID_STRIDE
        if (
            bank
            and mm.SID_BASE <= first <= mm.SID_LAST
            and (first < last) == (step == 1)
        ):
            out += _UNROLL
    return out


def place_state(headers, allocations, fields=()):
    """Keep indexed mutable arrays without a field proof outside zero page on MOS.

    A biased base plus index can wrap for a zero-page,X access but carry
    into the stack for an absolute,Y access to the same element.
    """

    def place(line):
        name, _, rest = line.removeprefix("uint8_t ").partition("[")
        size, initialized, value = rest.partition("] = ")
        moved = name in allocations and name not in fields and size.isdecimal()
        if not (moved and initialized and line.startswith("uint8_t ")):
            return [line]
        section = ".bss" if value.startswith("{0}") else ".data"
        return [
            "#ifdef __mos__",
            f'__attribute__((section("{section}")))',
            "#endif",
            line,
        ]

    for label, header in headers.items():
        placed = [new for line in header.split("\n") for new in place(line)]
        headers[label] = "\n".join(_direct_io(placed))


def trap_source(out_dir):
    """c64host's C64 `trap`, written as out_dir/cgen_trap.c: its own translation unit."""
    path = pathlib.Path(out_dir) / "cgen_trap.c"
    path.write_text(TRAP, encoding="utf-8")
    return path
