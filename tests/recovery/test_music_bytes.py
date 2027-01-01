"""Read split musical arithmetic without changing the preprocessed expressions."""

import pytest

from expanded_c import assert_expansion
from sidlifter.recovery.music import rewrite

HEADER = """#include <stdint.h>
extern uint8_t stored_frequency_lo[3], stored_frequency_hi[3];
extern uint8_t table_lo[256], table_hi[256];
"""
BODY = """#include "lift.h"
void step(uint8_t i, uint8_t note) {
    uint8_t x = stored_frequency_lo[i];
    uint8_t y = table_lo[note];
    uint8_t a = stored_frequency_hi[i];
    uint8_t b = table_hi[note];
    %s
}
"""
BORROW = "uint8_t c1=y>x; uint8_t v2=x-y; uint8_t v3=a-(b+c1);"
CARRY = "uint8_t v2=x+y; uint8_t c1=v2<y; uint8_t v3=a+b+c1;"


@pytest.mark.parametrize(
    "ops,bit,result",
    [
        (BORROW, "borrow", "difference"),
        (
            "uint8_t c1=x>y; uint8_t v2=y-x; uint8_t v3=b-(a+c1);",
            "borrow",
            "difference",
        ),
        (CARRY, "carry", "sum"),
    ],
)
def test_split(tmp_path, ops, bit, result):
    """A matched pair uses the low-byte flag for the same high-byte operation."""
    source = BODY % ops
    out, header, stats = rewrite(source, HEADER)
    assert stats["locals"]["step"] == {
        "c1": "frequency_" + bit,
        "v2": "frequency_" + result + "_lo",
        "v3": "frequency_" + result + "_hi",
    }
    assert set(stats["types"].values()) == {"uint8_t"}
    assert_expansion(tmp_path, (source, HEADER), (out, header, stats))


@pytest.mark.parametrize(
    "source",
    [
        BODY % BORROW.replace("y>x", "x>y"),
        BODY % BORROW.replace("a-(b", "b-(a"),
        BODY % BORROW.replace("b+c1", "b+y"),
        BODY % BORROW.replace("x-y;", "x-y;uint8_t copy=x-y;"),
        BODY % BORROW.replace("x-y;", "x-y; x=0;"),
        BODY % BORROW.replace("uint8_t v3=a-(b+c1);", "if(note){uint8_t v3=a-(b+c1);}"),
        BODY.replace("_hi[i]", "_hi[0]") % BORROW,
        BODY % CARRY.replace("v2<y", "v2<b"),
        BODY % CARRY.replace("a+b", "b+a"),
    ],
)
def test_unrelated(source):
    """Require matching width, lane, operand order and immutable inputs."""
    assert rewrite(source, HEADER)[:2] == (source, HEADER)


@pytest.mark.parametrize(
    "delta", ["x | ((uint16_t)y<<8)", "table_lo[i] | ((uint16_t)table_hi[i]<<8)"]
)
@pytest.mark.parametrize("op,tail", [("+", "+flag"), ("-", "+ (flag^1)")])
def test_delta(tmp_path, delta, op, tail):
    """Private helpers keep exact byte order, shift width and carry precedence."""
    source = f"""#include "lift.h"
void step(uint8_t i,uint8_t x,uint8_t y,uint8_t flag){{
  uint16_t v1=(stored_frequency_lo[i] | ((uint16_t)stored_frequency_hi[i]<<8))
                 {op} (({delta}) {tail});
  stored_frequency_lo[i]=v1;
}}"""
    header = HEADER + "#define sid_frequency_delta existing\n"
    result = rewrite(source, header)
    assert "sid_frequency_delta_2(" in result[0]
    assert "((sid_frequency_delta_2(" not in result[0]
    for host in (True, False):
        assert_expansion(tmp_path, (source, header), result, host)


@pytest.mark.parametrize(
    "delta",
    [
        "x | ((uint16_t)y<<4)",
        "x | (y<<8)",
        "x | ((uint16_t)x<<8)",
        "table_lo[i] | ((uint16_t)table_hi[0]<<8)",
    ],
)
def test_unsupported_delta(delta):
    """Partial word assemblies and unmatched indices stay explicit."""
    source = f"""void step(uint8_t i,uint8_t x,uint8_t y){{
      uint16_t v1=(stored_frequency_lo[i] | ((uint16_t)stored_frequency_hi[i]<<8)) + ({delta});
      stored_frequency_lo[i]=v1;
    }}"""
    assert "sid_frequency_delta" not in rewrite(source, HEADER)[0]
