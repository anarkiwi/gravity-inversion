"""Command sharing must preserve opcode guards, read sites, lanes and exits."""

import json
import subprocess

import pytest
from sidlifter.recovery.share_records import run, splice, transform
from sidlifter.recovery.share_check import check

HEADER = """#define A ((const uint8_t *)(B0 + 0))
#define A_ORG 0x10
#define B ((const uint8_t *)(B0 + 2))
#define B_ORG 0x20
#define dest0 ((uint8_t *)(B0 + 4))
#define dest1 ((uint8_t *)(B0 + 7))
"""
PREFIX = """#include <stdint.h>
#include "lift.h"
uint8_t B0[10], V0_f10[2];
uint16_t failure;
void trap(uint16_t code) {failure=code;}
static void first(uint8_t x, uint16_t addr);
static void second(uint8_t y, uint16_t start);
"""
FIRST = """static void first(uint8_t x, uint16_t addr) {
  if (x == 0xA0) {trap(1);}
  switch (x) {
  case 0xAB: {
    uint8_t item = A[(uint16_t)(1 + addr - A_ORG)];
    dest0[V0_f10[0]++] = item;
    break;
  }
  case 0xAC: {trap(2); break;}
  }
}
"""
SECOND = """static void second(uint8_t y, uint16_t start) {
  if (y == 0xA0) {trap(3);}
  switch (y) {
  case 0xAB: {
    uint8_t value = B[(uint16_t)(1 + start - B_ORG)];
    dest1[V0_f10[1]++] = value;
    break;
  }
  case 0xAC: {trap(4); break;}
  }
}
"""
CALLS = """void step(uint8_t x) {
  first(x, 0x10);
  second(x, 0x20);
}
"""
MAIN = b"""
int main(void){
 B0[1]=17; B0[3]=42;
 step(0xAB);
 if(B0[4]!=17 || B0[7]!=42 || V0_f10[0]!=1 || V0_f10[1]!=1) return 1;
 step(0xA0);
 if(failure!=3) return 2;
 step(0xAC);
 return failure!=4;
}
"""


def test_consolidate(tmp_path):
    """Check real argument substitution through two independent synthetic lanes."""
    case = tmp_path / "sample"
    case.mkdir()
    (tmp_path / "results.json").write_text('{"sample":{}}')
    (case / "lift.h").write_text(HEADER)
    (case / "lift.c").write_text(PREFIX + FIRST + SECOND + CALLS)
    dest = tmp_path / "result"
    run(tmp_path, dest)
    groups = json.loads((dest / "groups.json").read_text())["sample"]
    assert list(groups) == ["decode_a_commands"]
    rows = groups["decode_a_commands"]
    assert [r["bindings"]["fault_ac"] for r in rows] == ["2", "4"]
    result = (dest / "sample/lift.c").read_bytes()
    assert b"second(" not in result and b"first(" not in result
    binary = tmp_path / "verify"
    subprocess.run(
        ["gcc", "-O2", "-Wall", "-Werror", f"-I{case}", "-x", "c", "-", "-o", binary],
        input=result + MAIN,
        check=True,
    )
    subprocess.run([binary], check=True, timeout=10)
    assert check(tmp_path, dest)["sample"]["same_policy"]


@pytest.mark.parametrize(
    "old,new",
    [
        ("0xAB", "0xAD"),
        ("1 + start", "2 + start"),
        ("V0_f10[1]++", "V0_f10[1]--"),
        ("trap(3)", "other(3)"),
        ("uint8_t value", "static uint8_t value"),
        ("uint16_t start", "uint8_t start"),
        ("case 0xAC", "case 0xAE"),
    ],
)
def test_different(old, new):
    """Changes to dispatch, storage, destination effects or access block sharing."""
    source = (PREFIX + FIRST + SECOND.replace(old, new) + CALLS).encode()
    assert transform(source, HEADER) == (source, {})


@pytest.mark.parametrize("extra", ["void *p=&first;", "int opcode;", "#define F first"])
def test_escape(extra):
    """Do not remove referenced names or capture an external variable."""
    source = (PREFIX + FIRST + SECOND + CALLS + extra + "\n").encode()
    assert transform(source, HEADER) == (source, {})


def test_early():
    """A call before the shared definition needs a prototype."""
    source = (PREFIX + CALLS + FIRST + SECOND).encode()
    assert transform(source, HEADER) == (source, {})


def test_overlap():
    """Refuse ambiguous overlapping replacements."""
    with pytest.raises(ValueError, match="overlapping"):
        splice("data", [(0, 3, "x"), (2, 4, "y")])
