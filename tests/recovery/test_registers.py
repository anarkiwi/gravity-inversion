"""Preserve register address arithmetic and private flag definitions."""

import pytest
from expanded_c import assert_expansion
from sidlifter.recovery.registers import rewrite

HEADER = """#include <stdint.h>
void io_write(uint16_t, uint8_t);
#define SID_V1_CONTROL 101
#define SID_MODE_VOL 0xD418
"""


@pytest.mark.parametrize("host", [True, False])
def test_registers(tmp_path, host):
    """Keep the first voice's base distinct from the computed destination."""
    source = """#include "lift.h"
void play(uint8_t i,uint8_t x){
    io_write(0xD404+i,x|1);
    io_write(0xD40B,x|1);
    io_write(0xD412,x&0xFE);
    io_write(SID_MODE_VOL,x|0xF);
    io_write(0xD418,x&240);
    io_write(0xD416,1);
}"""
    result = rewrite(source, HEADER)
    body, header, stats = result
    assert "SID_V1_CONTROL_2+i,x|1" in body.replace(" ", "")
    assert "SID_V2_CONTROL" in body and "SID_GATE_BIT" in body
    assert "#define SID_CLEAR_GATE_MASK 0xFE" in header
    assert "#define SID_MODE_MASK 240" in header
    assert stats["sites"]["SID_MAX_VOLUME"] == [6]
    assert "#define SID_CUTOFF_HI 0xD416" in header
    assert_expansion(tmp_path, (source, HEADER), result, host)


def test_unresolved():
    """Unknown, indirect, stringified and non-SID writes have no register role."""
    source = """void f(int x){
    io_write(0xD020,x&0xFE);
    io_write(x+1,0);
    stringify(io_write(0xD404,x));
}
void g(void (*io_write)(int,int)){io_write(0xD400,0);}"""
    assert rewrite(source, HEADER)[:2] == (source, HEADER)
