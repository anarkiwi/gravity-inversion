"""Exercise indexed volatile register writes and their host callback equivalents."""

import subprocess

from sidlifter import (
    mos,
    mosio,
    moswindows,
)

_SOURCE = """#include <stdint.h>
void io_write(uint16_t, uint8_t);
uint8_t next(void);
extern uint8_t offsets[];
void output(void) {
    io_write((offsets[next()]) + 54272u, 51u);
}
"""


def test_indexed_register_write(tmp_path):
    """The volatile store preserves the dynamic index and exactly one evaluation."""
    units = {"play": _SOURCE, "other": "void f(void) {}"}
    maps = {"play": {6: "write"}}
    mosio.apply(units, {"source_maps": maps})
    code = units["play"]
    (line,) = maps["play"]
    assert (
        "GI_IO_WRITE_AT(54272u, (offsets[next()]), 51u)" in code.splitlines()[line - 1]
    )
    assert units["other"] == "void f(void) {}"
    path = tmp_path / "output.c"
    path.write_text(code)
    ir = subprocess.run(
        mos.command(
            *moswindows.flags(path), "-O0", "-S", "-emit-llvm", path, "-o", "-"
        ),
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "store volatile i8 51" in ir and "getelementptr i8" in ir
    assert ir.count("@next()") == 2
    assert "call void @io_write" not in ir
    driver = """
    #include <assert.h>
    uint8_t offsets[] = {8, 17};
    static int calls, writes;
    uint8_t next(void) { return calls++; }
    void io_write(uint16_t address, uint8_t data) {
        assert(address == 54280 && data == 51);
        ++writes;
    }
    int main(void) { output(); assert(calls == 1 && writes == 1); }
    """
    path.write_text(code + driver)
    exe = tmp_path / "test"
    subprocess.run(["gcc", "-Wall", "-Werror", path, "-o", exe], check=True)
    subprocess.run([exe], check=True)


def test_non_matching_write():
    """Preserve ordinary calls and reject shadowed macros or multiline addresses."""
    units = {
        "shadowed": "unsigned GI_IO_WRITE_AT;\n" + _SOURCE,
        "update": _SOURCE.replace("offsets[next()]", "offsets[i++]"),
        "assign": _SOURCE.replace("51u", "value = 51u"),
        "dynamic": _SOURCE.replace("54272u", "next()"),
        "signed": _SOURCE.replace("54272u", "23"),
        "multiline": _SOURCE.replace("+ 54272", "+\n54272"),
        "other": _SOURCE.replace("io_write", "different"),
    }
    saved = units.copy()
    mosio.apply(units, {})
    assert units == saved


def test_only_direct_byte_parameters():
    """Ignore wide parameters and mutable locals in the same function."""
    source = """
    void output(uint8_t b, uint16_t word) {
        uint8_t local = b;
        io_write(b + 54272u, 0u);
        io_write(word + 54273u, 0u);
        io_write(local + 54274u, 0u);
    }
    """
    units = {"play": source}
    mosio.apply(units, {"source_maps": {"play": {}}})
    code = units["play"]
    assert "GI_IO_WRITE_AT(54272u, (b), 0u)" in code
    assert "io_write(word + 54273u, 0u)" in code
    assert "io_write(local + 54274u, 0u)" in code


def test_named_register_and_bus_cycle():
    """A provider-defined address remains a symbol and the bus alias stays visible."""
    source = """#define SID_V_FREQ_LO0 0xd400u
#define io_bus_write io_write
void play(uint8_t offset) {
    io_bus_write(SID_V_FREQ_LO0 + offset, 0u);
    io_write(SID_V_FREQ_LO0 + offset, 1u);
    io_write(variable + offset, 2u);
}
"""
    units = {"play": source}
    mosio.apply(units, {"source_maps": {"play": {}}})
    assert "GI_IO_WRITE_AT(SID_V_FREQ_LO0, (offset), 1u)" in units["play"]
    assert "io_bus_write(SID_V_FREQ_LO0 + offset, 0u)" in units["play"]
    assert "io_write(variable + offset, 2u)" in units["play"]
