"""Arithmetic roles require a recurrence on the same storage and row."""

import pytest
from expanded_c import BYTE_ARRAYS, assert_expansion

from sidlifter import branchroles
from sidlifter.recovery.arithmetic_roles import rewrite

HEADER = BYTE_ARRAYS + """extern uint8_t voice_frequency_lo[8];
"""


def function(statement):
    """Place one update in a generated function with two independent indices."""
    return f'#include "lift.h"\nvoid update(uint8_t i, uint8_t j) {{ {statement} }}\n'


def roles(statement):
    """Resolve the generated aliases for each array."""
    return {
        name: value.removeprefix("stored_")
        for name, value in branchroles.rewrite(function(statement), HEADER)[1].items()
    }


@pytest.mark.parametrize("mutation", ["i++;", "array1[i]=0;", "array1[j]=4;"])
def test_snapshot(mutation):
    """A saved value cannot be reused after a potential clobber."""
    assert not roles("uint8_t v1=array1[i];" + mutation + "array1[i]=v1+1;")


@pytest.mark.parametrize(
    "code,role",
    [
        ("array1[i]=array1[i]+1;", "up_counter"),
        ("array1[i]=array1[i]-1;array1[i]=array1[i]+1;", "counter"),
        ("array1[i]=(array1[i]+1)&7;", "wrapped_counter"),
        ("array1[i]=(array1[i]+array2[i])&7;", "wrapped_accumulator"),
        ("array1[i]=(rows1_col2[j]>>2)&3;", "rows1_col2_bits2_to_3"),
        ("array1[i]=rows2_col1[j]&8;", "rows2_col1_bit3"),
        ("array1[i]=array1[i]&array2[i];", "bit_state"),
        ("array1[i]=(uint8_t)(2+array1[i]);", "accumulator"),
        (
            "voice_frequency_lo[i]=voice_frequency_lo[i]-array1[i];",
            "frequency_lo_decrement",
        ),
        ("voice_frequency_lo[i]=voice_frequency_lo[i]&array1[i];", "frequency_lo_mask"),
        ("uint8_t rows1_freq_index=rows2_col1[j]+array1[i];", "frequency_index_offset"),
        ("io_write(0xD400,voice_frequency_lo[i]+array1[i]);", "frequency_lo_offset"),
        ("x=rows1_freq_hi[array1[i]+rows2_col1[j]];", "frequency_index_offset"),
    ],
)
def test_arithmetic_roles(code, role):
    """Distinguish update roles from pitch index and SID operands."""
    assert roles(code)["array1"] == role


def test_carry():
    """Only a shift matching the retained remainder supports fractional carry."""
    code = "uint8_t v3=array1[i]+array2[i];array1[i]=v3&7;x=v3>>3;"
    assert roles(code)["array1"] == "fractional_accumulator"
    assert roles(code.replace(">>3", ">>4"))["array1"] == "wrapped_accumulator"


def test_bidirectional():
    """The same step can be used in opposite directions within a domain."""
    code = """if(i){voice_frequency_lo[j]=voice_frequency_lo[j]+array1[j];}
    else{voice_frequency_lo[j]=voice_frequency_lo[j]-array1[j];}"""
    assert roles(code)["array1"] == "frequency_lo_delta"
    assert not roles(code.replace("voice_frequency_lo", "voice_pulse_width_lo", 2))


@pytest.mark.parametrize(
    "code",
    [
        "array1[i]=array1[i]*2;",
        "array1[i]=array1[i]+array1[i];",
        "array1[i]=1-array1[i];",
        "array1[i]=array2[i]&0x40;",
        "array1[i]=rows2_col2[j]&0x55;",
        "array1[i]=(rows2_col2[j]>>7)&7;",
        "array1[i]=(rows2_col2[j]>>j)&3;",
        "array1[i++]=array1[i++]+1;",
        "array1[i]=array1[i]+1;array1[i]=array1[i]^1;",
        "x=rows1_freq_hi[array1[i]+array2[j]];",
        "x=rows1_freq_hi[array1[i]-rows1_col1[j]];",
    ],
)
def test_exclusions(code):
    """Reject conflicting evidence and arithmetic without an identifiable base."""
    assert not roles(code)


def test_compound():
    """Native updates and expanded recurrences provide equivalent evidence."""
    assert roles("array1[i]++;--array2[i];") == {
        "array1": "up_counter",
        "array2": "down_counter",
    }
    assert roles("array1[i]+=array2[i];") == roles("array1[i]=array1[i]+array2[i];")
    assert roles("array1[i]&=array3[i];")["array3"] == "mask"


def test_word():
    """A full word adjustment provides separate evidence for both bytes."""
    code = """uint16_t x=(((uint16_t)voice_frequency_hi[i]<<8)|voice_frequency_lo[i])
             - (((uint16_t)array1[i]<<8)|array2[i]);"""
    assert roles(code) == {
        "array1": "frequency_hi_decrement",
        "array2": "frequency_lo_decrement",
    }
    assert not roles(code.replace("array1[i]", "array1[j]"))


@pytest.mark.parametrize(
    "statement, role",
    [
        ("voice_frequency_lo[i] = voice_frequency_lo[i] + array1[i];", "frequency"),
        ("array1[i] = array1[i] + array2[i];", "accumulator"),
    ],
)
@pytest.mark.parametrize("host", [False, True])
def test_recurrence(tmp_path, statement, role, host):
    """A recurrence names the operand while preserving expanded syntax."""
    code = function(statement)
    result, header, stats = rewrite(code, HEADER)
    alias = stats["aliases"]["array1"]
    assert role in alias
    assert alias in result
    assert_expansion(tmp_path, (code, HEADER), (result, header, stats), host)


@pytest.mark.parametrize(
    "statement",
    [
        "array1[i] = array1[j] + array2[i];",
        "array1[i] = array2[i] + array3[i];",
    ],
)
def test_independent_inputs(statement):
    """Distinct indices or independent inputs leave the assignment unchanged."""
    code = function(statement)
    result, header, stats = rewrite(code, HEADER)
    assert (result, header) == (code, HEADER)
    assert not stats["aliases"]
