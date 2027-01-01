"""Evidence propagation across generated translation units' state columns."""

import pytest
from expanded_c import assert_expansion
from sidlifter.recovery.state_fields import rewrite

HEADER = """#include <stdint.h>
#define C0_LEN 256
extern uint8_t C0[C0_LEN];
#define array1 ((uint8_t *)(C0 + 4))
#define array2 (C0 + 5)
#define array3 (C0 + 4)
#define array4 (C0 + 16)
#define c0_record(base, offset) C0[(base)+(offset)]
extern uint8_t voice_frequency_lo[3],voice_frequency_hi[3],voice_control[3];
"""
STORE = """#include "lift.h"
void decode(uint16_t base,uint8_t i){
  array1[i]=c0_record(base,3);
}
"""


def test_cycle_and_alias(tmp_path):
    """An exact alias and a cycle can connect to one stable voice consumer."""
    code = STORE + """
void copy(uint8_t i){
  array4[i]=array3[i];
  array1[i]=array4[i];
}
void update(uint8_t j){
  uint8_t v4=array4[j];
  voice_frequency_lo[j]=v4;
}
"""
    result, header, stats = rewrite(code, HEADER)
    assert "read_saved_frequency_lo(base)" in result
    assert "saved_frequency_lo[i]" in result
    assert stats["sites"][0]["role"] == "frequency_lo"
    assert_expansion(tmp_path, (code, HEADER), (result, header, stats))


@pytest.mark.parametrize(
    "extra",
    [
        "voice_frequency_hi[i]=array3[i];voice_control[i]=array1[i];",
        "voice_frequency_hi[i]=array1[i];array3[i]=voice_control[i];",
        "voice_frequency_lo[i]=array2[i];",
        "voice_frequency_lo[i]=array1[i+1];",
        "array4[i]=array1[i];array1[i]=array4[i];",
        "uint8_t v1=array1[i];v1++;voice_control[i]=v1;",
        "io_write(SID_V_PW_LO(0)+i,array1[i]<<4);",
        "voice_control[i]=array1[i]+1;",
    ],
)
def test_unresolved(extra):
    """Reject conflicting, incomplete and non-preserving paths."""
    code = STORE + "void update(uint8_t i){" + extra + "}"
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


@pytest.mark.parametrize("op,role", [("+", "increment"), ("-", "decrement")])
def test_adjustments(op, role):
    """Both halves of a word must reference the same voice lane."""
    code = STORE + """
void update(uint8_t i){
 uint8_t v1=array1[i];
 uint16_t v2=((uint16_t)array2[i]<<8)|v1;
 uint16_t v3=((uint16_t)voice_frequency_hi[i]<<8)|voice_frequency_lo[i];
 uint16_t v4=v3 OP v2;
}
""".replace("OP", op)
    result, _, stats = rewrite(code, HEADER)
    assert f"read_frequency_{role}_lo(base)" in result
    assert stats["locals"]["update"]["v1"] == f"frequency_{role}_lo"
    assert not rewrite(code.replace("array2[i]", "array2[0]"), HEADER)[2]["sites"]


def test_nibbles_and_mask():
    """Require both pulse destinations and preserve masked control semantics."""
    code = STORE + """
void apply(uint8_t i,uint16_t base){
 array2[i]=c0_record(base,4);
 uint8_t v1=array1[i];
 io_write(SID_V_PW_LO(0)+i,v1<<4);
 io_write(SID_V_PW_HI(0)+i,v1>>4);
 io_write(SID_V_CTRL(0)+i,array2[i]&mask);
}
"""
    result, _, stats = rewrite(code, HEADER)
    assert "read_pulse_width_bits(base)" in result
    assert "read_control_bits(base)" in result
    assert len(stats["sites"]) == 2


def test_output_offset():
    """Separate additions to the emitted value from persistent increments."""
    code = STORE + """
void output(uint8_t i){
 uint16_t v2=((uint16_t)array2[i]<<8)|array1[i];
 uint16_t v3=((uint16_t)voice_frequency_hi[i]<<8)|voice_frequency_lo[i];
 io_write(0xD401+i,(uint16_t)(v3+v2)>>8);
}
"""
    result, _, stats = rewrite(code, HEADER)
    assert "read_frequency_offset_lo(base)" in result
    (consumer,) = stats["sites"][0]["consumers"]
    assert "io_write" in code.splitlines()[consumer - 1]


def test_conflict_on_intermediate():
    """Propagate contradictory writers through the entire copy path."""
    code = STORE + """
void copy(uint8_t i){
  array4[i]=array1[i];
  array4[i]=voice_control[i];
  voice_frequency_lo[i]=array4[i];
}
"""
    assert rewrite(code, HEADER)[:2] == (code, HEADER)
