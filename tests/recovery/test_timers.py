"""Structural counter, reload, modulation and terminal tests."""

import pytest
from expanded_c import BYTE_ARRAYS, assert_expansion
from sidlifter.recovery.timers import rewrite

HEADER = BYTE_ARRAYS + """#define array4 (C0 + 28)
#define array5 (C0 + 4)
#define c0_record(base, offset) C0[(base)+(offset)]
extern uint8_t voice_frequency_lo[8];
"""
TICK = """uint8_t v1=array1[i];
array1[i]=v1-1;
"""


def function(body):
    """Wrap a generated update with two row variables."""
    return "void f(uint8_t i,uint8_t j){" + body + "}"


def test_reload_and_fields(tmp_path):
    """A reload interval and a modulation step survive expansion exactly."""
    code = """#include "lift.h"
void decode(uint8_t i,uint16_t addr){
  array2[i]=c0_record(addr,2);
  array3[i]=c0_record(addr,3);
}
""" + function(
        TICK + """
if(v1!=1){
  uint8_t v2=voice_frequency_lo[i];
  voice_frequency_lo[i]=v2+array3[i];
  return;
}
array1[i]=array2[i];
"""
    )
    result, header, stats = rewrite(code, HEADER)
    assert "read_frequency_reload(addr)" in result
    assert "read_frequency_rise_step(addr)" in result
    compact = "".join(result.split())
    assert "frequency_countdown[i]=frequency_reload[i]" in compact
    assert "if(frequency_countdown_value!=1)" in compact
    assert_expansion(tmp_path, (code, HEADER), (result, header, stats))


@pytest.mark.parametrize(
    "body",
    [
        TICK,
        TICK + "if(v1==2)return;",
        TICK + "if(other())return;if(v1==1)return;",
        TICK + "array1[i]=0;if(v1==1)return;",
        TICK.replace("array1[i]=", "array1[j]=") + "if(v1==1)return;",
        TICK.replace("v1-1", "v1-2") + "if(v1==1)return;",
        TICK.replace("array1[i]=", "i++;array1[i]=") + "if(v1==1)return;",
        TICK.replace("array1[i]=", "array1[i]=0;array1[i]=") + "if(v1==1)return;",
        "if(voice_frequency_lo[i]>array2[i]){voice_frequency_lo[j]=array2[i];}",
        "if(voice_frequency_lo[i]>array2[i]){work();}voice_frequency_lo[i]=array2[i];",
    ],
)
def test_insufficient(body):
    """A decrement and an arbitrary conditional are insufficient."""
    code = function(body)
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_alternative():
    """Signed and unsigned expiry checks use different thresholds."""
    body = TICK + """
if(codechk(i,v1)){trap(1);}
if(v1==1){array1[i]=array2[i]&127;}else{
 saved_pulse_width_bits[i]=saved_pulse_width_bits[i]-array3[i];}
uint8_t v3=array4[i];
array4[i]=v3-1;
if((int8_t)(v3-1)<=-1)return;
"""
    roles = rewrite(function(body), HEADER)[2]["aliases"]
    assert roles["array2"] == "pulse_width_reload_bits"
    assert roles["array3"] == "pulse_width_fall_step"
    assert roles["array4"] == "countdown"


def test_conflict():
    """Contradictory roles at identical byte displacements remain anonymous."""
    body = TICK + """
if(v1!=1)return;
array1[i]=array2[i];
if(voice_frequency_lo[i]>array5[i]){voice_frequency_lo[i]=array5[i];}
"""
    roles = rewrite(function(body), HEADER)[2]["aliases"]
    assert "array1" not in roles and "array5" not in roles


def test_limit():
    """A guarded copy of the compared endpoint supplies a limit."""
    body = """uint8_t v4=voice_frequency_lo[i];
if(v4>array2[i]){return;}
voice_frequency_lo[i]=array2[i];
"""
    assert rewrite(function(body), HEADER)[2]["aliases"] == {
        "array2": "frequency_limit_lo"
    }


def test_unconditional_copy():
    """An assignment on both paths does not imply a reload."""
    body = TICK + "if(v1!=1){work();}array1[i]=array2[i];"
    assert "array2" not in rewrite(function(body), HEADER)[2]["aliases"]
