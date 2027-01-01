"""Read effects in the C64 driver model."""

import pytest
from vagrant_moses import memmap as mm
from sidlifter.c64host import cgen


def test_volatile_window():
    """The whole I/O page is volatile."""
    assert mm.VOLATILE == ((0xD000, 0xE000),)
    assert not hasattr(cgen, "VOLATILE")


#: Per chip, ``(mirror base, stride, last address, offsets whose read changes state)``.
READ_EFFECTS = (
    (mm.VIC_BASE, mm.VIC_STRIDE, 0xD3FF, {0x1E, 0x1F}),
    (mm.CIA1_BASE, mm.CIA_STRIDE, 0xDCFF, {mm.TOD_10THS, mm.TOD_HR, mm.ICR}),
    (mm.CIA2_BASE, mm.CIA_STRIDE, 0xDDFF, {mm.PRB, mm.TOD_10THS, mm.TOD_HR, mm.ICR}),
)


@pytest.mark.parametrize("base,stride,last,regs", READ_EFFECTS)
def test_read_effect_registers(base, stride, last, regs):
    """Each chip's registers with read effects are sensitive in every mirror, no others."""
    sens = set(cgen.SENSITIVE)
    assert {r - base for r in cgen.SENSITIVE_REGISTERS if base <= r <= last} == regs
    for mirror in range(base, last + 1, stride):
        assert {a - mirror for a in sens if mirror <= a < mirror + stride} == regs


def test_sid_latch_registers():
    """A SID read only loads the bus latch: sensitive where its page-cross fix-up leaves
    the SID (page ``$D7``), elsewhere reloaded by that fix-up."""
    sid = {a for a in cgen.SENSITIVE if mm.SID_BASE <= a <= mm.SID_LAST}
    assert cgen.SID_LATCH_REGISTERS == {0xD419, 0xD41A, 0xD41B, 0xD41C}
    assert sid == {
        m + r for m in range(0xD700, 0xD800, mm.SID_STRIDE) for r in range(0x19, 0x1D)
    }


def test_sensitive_set():
    """Volatile-value and write-only registers, colour RAM and I/O 1/2 are not sensitive."""
    sens = set(cgen.SENSITIVE)
    assert len(sens) == 16 * 2 + 8 * 4 + 16 * 3 + 16 * 4
    for kept in (0xD01E, 0xD3DF, 0xD7FB, 0xDC08, 0xDC0B, 0xDCFD, 0xDD01, 0xDDF1):
        assert kept in sens
    for dropped in (
        0xD011,
        0xD012,
        0xD013,
        0xD019,
        0xD418,
        0xD419,
        0xD41B,
        0xD6FC,
        0xDC00,
        0xDC01,
        0xDC04,
        0xDC09,
        0xDC0C,
        0xDD00,
        0xD800,
        0xDF00,
    ):
        assert dropped not in sens


def test_mos_state_placement():
    """Only writable storage of a translated array needs an explicit section."""
    mutable = "uint8_t memory_1[2] = {0, 1};"
    other = "const uint8_t memory_2[2] = {2, 3};\nuint8_t scratch[1];"
    headers = {0: mutable + "\n" + other, 1: other + "\n" + mutable}
    cgen.place_state(headers, {"memory_1": (0, 1), "memory_2": (2, 3)})
    for header in headers.values():
        assert header.count('section(".data")') == 1
        assert other in header
        assert (
            '#ifdef __mos__\n__attribute__((section(".data")))\n#endif\n' + mutable
            in header
        )


def test_zero_initialized_mos_storage():
    """C's all-zero aggregate initializer belongs in the zeroed data section."""
    headers = {0: "uint8_t m[3] = {0};", 1: "uint8_t m[3] = {0, 1, 0};"}
    cgen.place_state(headers, {"m": (0, 2)})
    assert 'section(".bss")' in headers[0]
    assert 'section(".data")' in headers[1]


def test_packed_instance_fields_allow_zero_page():
    """The selector addresses compact elements without a biased base."""
    row = "uint8_t lane[3] = {1, 2, 3};"
    headers = {0: row + "\nuint8_t table[20] = {0};"}
    cgen.place_state(
        headers, {"lane": (2, 16), "table": (18, 37)}, {"lane": (2, 9, 16)}
    )
    assert headers[0].startswith(row)
    assert headers[0].count("section(") == 1


@pytest.mark.parametrize(
    "first,last,step,unroll",
    [
        (mm.SID_BASE + 24, mm.SID_BASE, 65535, True),
        (mm.SID_BASE, mm.SID_BASE + 1, 1, True),
        (mm.SID_BASE, mm.SID_BASE + mm.SID_STRIDE, 1, False),
        (mm.SID_BASE, mm.SID_BASE + 1, 65535, False),
        (mm.CIA1_BASE, mm.CIA1_BASE + 1, 1, False),
    ],
)
def test_sid_init_ports(first, last, step, unroll):
    """Specialize bounded register writes on MOS, retaining both strobes in order."""
    source = f"""    addr = {first}u;
    for (;;) {{
        io_write(addr, 8u);
        io_write(addr, 0u);
        if (!(addr != {last}u)) {{
            return;
        }}
        addr = addr + {step}u;
    }}
"""
    headers = {0: source}
    cgen.place_state(headers, {})
    pragma = "#ifdef __mos__\n#pragma clang loop unroll(full)\n#endif\n"
    assert (pragma in headers[0]) == unroll
    assert headers[0].replace(pragma, "") == source
