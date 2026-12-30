"""Device read effects and the generated driver interface."""

import pathlib
import re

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

_STATE = re.compile(r"^uint8_t (\w+)\[\d+\] = (\{0\})?", re.M)


_IO_RUN = re.compile(
    r"^    (\w+) = (\d+)u;\n"
    r"(    for \(;;\) \{\n"
    r"(?:        io_write\(\1, \d+u\);\n)+"
    r"        if \(!\(\1 != (\d+)u\)\) \{\n"
    r"            (?:break|return);\n        \}\n"
    r"        \1 = \1 \+ (1|65535)u;\n    \})",
    re.M,
)


def _direct_io(match):
    """Expose constant MOS port addresses for a sweep of one SID register bank."""
    first, last = int(match[2]), int(match[4])
    if (
        not mm.SID_BASE <= first <= mm.SID_LAST
        or first // mm.SID_STRIDE != last // mm.SID_STRIDE
        or (first < last) != (match[5] == "1")
    ):
        return match[0]
    directive = "#ifdef __mos__\n#pragma clang loop unroll(full)\n#endif\n"
    return match[0].replace(match[3], directive + match[3])


def place_state(headers, allocations, fields=()):
    """Keep indexed mutable arrays without a field proof outside zero page on MOS.

    A biased base plus index can wrap for a zero-page,X access but carry
    into the stack for an absolute,Y access to the same element.
    """

    def place(match):
        if match[1] not in allocations or match[1] in fields:
            return match[0]
        section = ".bss" if match[2] else ".data"
        return (
            f'#ifdef __mos__\n__attribute__((section("{section}")))\n#endif\n'
            + match[0]
        )

    for label, header in headers.items():
        headers[label] = _IO_RUN.sub(_direct_io, _STATE.sub(place, header))


def trap_source(out_dir):
    """c64host's C64 `trap`, written as out_dir/cgen_trap.c: its own translation unit."""
    path = pathlib.Path(out_dir) / "cgen_trap.c"
    path.write_text(TRAP, encoding="utf-8")
    return path
