"""Case sharing across dispatchers with independent control flow and storage."""

import subprocess

import pytest

from sidlifter.recovery.command_cases import transform
from sidlifter.recovery.traversal import parse

HEADER = """#define O0_1 ((const uint8_t *)(B0 + 0))
#define O0_1_ORG 0x10
#define O0_2 ((const uint8_t *)(B0 + 4))
#define O0_2_ORG 0x20
"""
PREFIX = """#include <stdint.h>
#include "lift.h"
uint8_t B0[8], V0_f00[2], V0_f01[2], V0_f02[2];
"""
FIRST = """static void first(uint8_t v1, uint16_t ptr_R0) {
  switch (v1) {
  case 0x94: {
    uint8_t v8 = O0_1[(uint16_t)(1 + ptr_R0 - O0_1_ORG)];
    uint8_t v9 = V0_f00[0];
    V0_f00[0] = v9 + 1;
    if (v8 & 0x80) {
      V0_f01[0] = v8 & 0x7F;
      V0_f02[0] = v9;
    } else {
      V0_f01[0] = v8 + 2;
      V0_f02[0] = v9 + 3;
    }
    break;
  }
  case 0x95: {
    V0_f00[0] = 17;
    break;
  }
  }
}
"""
SECOND = """static void second(uint8_t v1, uint16_t ptr_R0) {
  switch (v1) {
  case 0x90: {
    V0_f02[1] = 71;
    break;
  }
  case 0x94: {
    uint8_t v16 = O0_2[(uint16_t)(1 + ptr_R0 - O0_2_ORG)];
    uint8_t v17 = V0_f00[1];
    V0_f00[1] = v17 + 1;
    if (v16 & 0x80) {
      V0_f01[1] = v16 & 0x7F;
      V0_f02[1] = v17;
    } else {
      V0_f01[1] = v16 + 2;
      V0_f02[1] = v17 + 3;
    }
    break;
  }
  }
}
"""
MAIN = b"""
int main(void) {
  B0[1] = 0x8A;
  B0[6] = 7;
  V0_f00[0] = 255;
  V0_f00[1] = 4;
  first(0x94, 0x10);
  if (V0_f00[0] || V0_f01[0] != 10 || V0_f02[0] != 255) return 1;
  if (V0_f00[1] != 4 || V0_f01[1] || V0_f02[1]) return 2;
  second(0x94, 0x21);
  if (V0_f00[1] != 5 || V0_f01[1] != 9 || V0_f02[1] != 7) return 3;
  first(0x90, 0x10);
  second(0x95, 0x21);
  if (V0_f00[0] || V0_f02[1] != 7) return 4;
  first(0x95, 0x10);
  second(0x90, 0x21);
  return V0_f00[0] != 17 || V0_f02[1] != 71;
}
"""


def test_shared_case(tmp_path):
    """Separate origin, base, lane and sibling behavior survive extraction."""
    source = (PREFIX + FIRST + SECOND).encode()
    result, report = transform(source, HEADER)
    assert report
    _, functions = parse(result)
    assert {"first", "second"} <= functions.keys()
    assert len(functions) == 3
    assert result.count(b"case 0x94:") == 2
    (tmp_path / "lift.h").write_text(HEADER)
    binary = tmp_path / "check"
    subprocess.run(
        [
            "gcc",
            "-O2",
            "-Wall",
            "-Werror",
            f"-I{tmp_path}",
            "-x",
            "c",
            "-",
            "-o",
            binary,
        ],
        input=result + MAIN,
        check=True,
    )
    subprocess.run([binary], check=True, timeout=10)


@pytest.mark.parametrize(
    "old,new",
    [
        ("case 0x94:", "case 0x98:"),
        ("v16 & 0x80", "v16 & 0x40"),
        ("v16 & 0x7F", "v16 | 0x7F"),
        ("v17 + 3", "v17 - 3"),
        ("1 + ptr_R0", "2 + ptr_R0"),
        ("V0_f01[1] = v16 + 2", "V0_f01[0] = v16 + 2"),
    ],
)
def test_incompatible(old, new):
    """Keep unlike tags, predicate masks, operators and lane relationships separate."""
    source = (PREFIX + FIRST + SECOND.replace(old, new)).encode()
    assert transform(source, HEADER)[0] == source


def test_escaping_return():
    """An early function return cannot be replaced by a helper-local return."""
    source = (
        (PREFIX + FIRST + SECOND)
        .replace("} else {", "  return;\n    } else {")
        .encode()
    )
    assert transform(source, HEADER)[0] == source


def test_paths():
    """A shared prefix leaves different dispatcher continuations intact."""

    source = PREFIX + FIRST.replace("break;", "return;", 1) + SECOND
    data, groups = transform(source.encode(), HEADER)
    rewritten = data.decode()
    assert len(groups["command_94"]["sites"]) == 2
    assert rewritten.count("return;") == 1
    assert rewritten.count("break;") == 3


def test_state():
    """A lane-specific byte destination must still be written through."""
    body = """
static void tick0(uint8_t x) {
  switch (x) {
  case 0xA2: {
    S_A = 2;
    S_A += 3;
    S_A ^= 1;
    S_A = S_A + 9;
    S_A = S_A & 7;
    S_A += 6;
    break;
  }
  }
}
"""
    code = (
        "uint8_t S_A = 0;\nuint8_t S_B = 0;\n"
        + body
        + body.replace("tick0", "tick1").replace("S_A", "S_B")
    )
    out, _ = transform(code.encode(), "")
    assert b"command_a2(&S_A)" in out and b"command_a2(&S_B)" in out
    assert b"(*state) += 3" in out


def test_non_closed():
    """Do not move parameter updates, macros with context, or live temporaries."""
    for fragment in ["ptr_R0++;", "return;", "use(__LINE__);"]:
        code = (PREFIX + FIRST + SECOND).replace(
            "    if (v", f"    {fragment}\n    if (v"
        )
        assert not transform(code.encode(), HEADER)[1]
