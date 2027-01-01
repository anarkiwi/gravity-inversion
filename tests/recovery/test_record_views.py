"""Records addressed through pointers, compared with the accesses they replace."""

import subprocess

from sidlifter.recovery.record_views import rewrite

HEADER = """#include <stdint.h>
#define C0_LEN 64
#define C0_ORG 0x1000
#define R0_LEN 8
#define R0_ORG 0x0010
#define CGEN_IX(a, b, y) ((a) + (uint16_t)(b))[y]
#define c0_record(addr, off) CGEN_IX(C0, (addr) - C0_ORG, (off))
#define c0_indirect(addr, off) C0[(uint16_t)((addr) + (off) - C0_ORG)]
#define cursor_r0_00() (R0[0] | ((uint16_t)R0[1] << 8))
#define O0 (C0 + 4)
#define O0_ORG 0x1004
#define read_pitch(addr) O0[(uint16_t)((addr) - O0_ORG)]
#define read_next(base) c0_record((base), 1)
#define cell_at(block, addr) block[(addr) - block##_ORG]
#define CGEN_STORAGE uint8_t C0[C0_LEN]; uint8_t R0[R0_LEN];
"""
SOURCE = """
CGEN_STORAGE
uint8_t step(uint16_t at, uint8_t y) {
  uint8_t first = c0_record(at, 3);
  c0_indirect(cursor_r0_00(), 1) = first + c0_record(at, y);
  C0[(uint16_t)((uint16_t)(2 + at) - C0_ORG)] ^= c0_record(at, c0_record(at, 0));
  return CGEN_IX(C0, at - C0_ORG, (uint8_t)(y + 1)) + read_pitch(at) +
         read_next(at) + cell_at(C0, at) + C0[(uint16_t)(at + y + 4 - C0_ORG)] +
         C0[5 + at - C0_ORG];
}
"""
HARNESS = """
int main(void) {
  unsigned sum = 0;
  for (int i = 0; i < C0_LEN; ++i) C0[i] = i * 7 + 1;
  R0[0] = 0x08; R0[1] = 0x10;
  for (int y = 0; y < 8; ++y) sum = sum * 31 + step(0x1004 + y, y);
  for (int i = 0; i < C0_LEN; ++i) sum = sum * 31 + C0[i];
  return sum % 251;
}
"""


def status(tmp_path, name, header, code):
    """Exit status of the harness over one version of the source."""
    exe = tmp_path / name
    subprocess.run(
        ["gcc", "-Wall", "-Werror", "-O2", "-x", "c", "-", "-o", exe],
        check=True,
        input=header + code + HARNESS,
        text=True,
    )
    return subprocess.run([exe], check=False).returncode


def test_members_replace_pointer_accesses(tmp_path):
    """Constant displacements become fields, the others index the bytes."""
    result, header, stats = rewrite(SOURCE, HEADER)
    assert stats["sites"] == {"C0": 8}
    assert stats["macros"] == ["c0_indirect", "c0_record", "read_pitch"]
    assert "uint8_t first = c0_at(at)->field3;" in result
    assert "c0_at(cursor_r0_00())->field1 = first + c0_record(at, y);" in result
    assert "c0_at(at)->field2 ^= c0_record(at, c0_at(at)->field0);" in result
    assert "c0_at(at)->bytes[(uint8_t)(y + 1)] + read_pitch(at)" in result
    assert "cell_at(" not in result and "c0_at(at)->bytes[y + 4]" in result
    assert "c0_at(at)->field5;" in result
    assert "uint8_t bytes[64];" in result and "uint8_t pitch;" in result
    assert "#define read_pitch(addr) (o0_at(addr)->pitch)" in header
    assert "#define c0_record(addr, off) (c0_at(addr)->bytes[off])" in header
    assert "#define read_next(base) c0_record((base), 1)" in header
    old = status(tmp_path, "old", HEADER, SOURCE)
    assert status(tmp_path, "new", header, result) == old


def test_unproven_addresses_stay():
    """A byte index, a foreign origin and a negative displacement are no record."""
    source = """
CGEN_STORAGE
uint8_t f(uint8_t i, uint16_t at) {
  return C0[(uint16_t)(i + 0x1004 - C0_ORG)] + C0[(uint16_t)(at - R0_ORG)] +
         C0[(uint16_t)(at - 1 - C0_ORG)] + C0[at - R0_ORG] + other(at, 1);
}
"""
    plain = "".join(line for line in HEADER.splitlines(True) if "addr" not in line)
    assert rewrite(source, plain) == (source, plain, {"sites": {}})
    assert rewrite("void f(void) {}\n", HEADER)[0] == "void f(void) {}\n"
