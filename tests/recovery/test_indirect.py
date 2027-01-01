"""Regression checks for indirect lvalues, address provenance and alpha-renaming."""

import pytest
from expanded_c import assert_expansion

from sidlifter.recovery.indirect import rewrite

HEADER = """#include <stdint.h>
#define R0_LEN 4
#define R0_ORG 0x80
#define K_AB 0x80
#define C0_ORG 0x200
#define CGEN_IX(a,b,y) ((a)+(uint16_t)(b))[y]
#define state_c0_10 C0[16]
#define state_c0_11 C0[17]
"""
SOURCE = """#include "lift.h"
uint8_t R0[4], C0[512];
uint8_t f(uint16_t v1,uint8_t i) {
  C0[v1-C0_ORG]++;
  C0[(uint16_t)((R0[(uint16_t)(K_AB-R0_ORG)] | ((uint16_t)R0[1]<<8))+i-C0_ORG)] = 1;
  C0[(uint16_t)((state_c0_10 | ((uint16_t)state_c0_11 << 8))+i-C0_ORG)]++;
  return CGEN_IX(C0, v1-C0_ORG, 2);
}
"""


def test_expansion(tmp_path):
    """Absolute and origin-relative views preserve write and read syntax."""
    result, header, stats = rewrite(SOURCE, HEADER)
    assert stats["pairs"] == 2 and stats["indirect"] == 2
    assert "cell_at(C0, record_addr)++" in result
    assert "c0_indirect(cursor_r0_00(), i)" in result
    assert "c0_record(record_addr, 2)" in result
    assert "cursor_c0_10()" in header
    assert_expansion(tmp_path, (SOURCE, HEADER), (result, header, stats))


@pytest.mark.parametrize(
    "expr",
    [
        "C0[v1 - R0_ORG]",
        "C0[(uint16_t)((R0[0] | ((uint16_t)R0[2]<<8))+i-C0_ORG)]",
        "C0[(uint16_t)((R0[i] | ((uint16_t)R0[1]<<8))+i-C0_ORG)]",
        "C0[(uint16_t)((R0[0] + ((uint16_t)R0[1]<<8))+i-C0_ORG)]",
        "C0[(uint16_t)((R0[0] | ((uint16_t)R0[7]<<8))+i-C0_ORG)]",
        "C0[(uint16_t)((S[0] | ((uint16_t)S[1]<<8))+i-C0_ORG)]",
        "CGEN_IX(C0, v1-R0_ORG, 1)",
        "CGEN_IX(C0, i-C0_ORG, 1)",
        "C0[(uint8_t)(v1-C0_ORG)]",
        "rdC0(v1,2)",
    ],
)
def test_unproven(expr):
    """Ignore incompatible origins, uncertain byte pairs and other accessors."""
    source = f"void f(uint16_t v1,uint8_t i){{return {expr};}}"
    assert rewrite(source, HEADER)[:2] == (source, HEADER)
