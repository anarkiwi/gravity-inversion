"""Semantic word rendering under exact preprocessing equivalence."""

import pytest
from expanded_c import assert_expansion

from sidlifter.recovery.music import rewrite

HEADER = """#ifndef LIFT_H
#define LIFT_H
#include <stdint.h>
extern uint8_t voice_frequency_hi[3], voice_frequency_lo[3];
extern uint8_t array1[3], array2[3];
extern uint16_t sink;
#endif
"""
CODE = """#include "lift.h"
void update(uint8_t i) {
    uint16_t v1=((uint16_t)voice_frequency_hi[i]<<8)|voice_frequency_lo[i];
    uint16_t v2=((uint16_t)array2[i]<<8)|array1[i];
    uint16_t v3=(uint16_t)(v2+v1);
    uint16_t v4=v3-v2;
    sink=v4;
}
"""


@pytest.mark.parametrize("host", [True, False])
@pytest.mark.parametrize("domain", ["frequency", "pulse_width"])
def test_words(tmp_path, domain, host):
    """Keep explicit casts, subtraction order and lane addressing."""
    code = CODE.replace("frequency", domain)
    header = HEADER.replace("frequency", domain)
    result, definitions, stats = rewrite(code, header)
    assert f"sid_{domain}_word_t {domain}_word" in result
    assert f"sid_{domain}_delta_t {domain}_delta" in result
    assert f"{domain}_word_2-{domain}_delta" in result.replace(" ", "")
    assert f"#define sid_{domain}_word_t uint16_t" in definitions
    assert_expansion(tmp_path, (code, header), (result, definitions, stats), host)


@pytest.mark.parametrize(
    "replacement", ["voice_frequency_hi[0]", "voice_pulse_width_hi[i]", "other[i]"]
)
def test_bad_pair(replacement):
    """A mismatched lane or register pair gives no arithmetic evidence."""
    code = CODE.replace("voice_frequency_hi[i]", replacement)
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


@pytest.mark.parametrize("statement", ["escape(&v1);", "v1++;", "v1=0;"])
def test_unsafe(statement):
    """Escaped or reassigned words cannot seed arithmetic."""
    code = CODE.replace("sink=v4;", statement)
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_conflict():
    """Reject the full dependent chain for operands shared between domains."""
    code = CODE.replace(
        "sink=v4;",
        """
    uint16_t v5=((uint16_t)voice_pulse_width_hi[i]<<8)|voice_pulse_width_lo[i];
    uint16_t v6=v5-v2;
    sink=v6;
    """,
    )
    result, _, stats = rewrite(code, HEADER)
    assert set(stats["locals"]["update"]) == {"v1", "v5"}
    assert "uint16_tv4=v3-v2" in result.replace(" ", "")
    assert stats["evidence"]["update"]["v2"]["roles"] == [
        "frequency_delta",
        "pulse_width_delta",
    ]


def test_saved_delta():
    """Recover adjustments through previously named storage."""
    code = CODE.replace("array2", "saved_frequency_increment_hi").replace(
        "array1", "saved_frequency_increment_lo"
    )
    assert "sid_frequency_delta_t" in rewrite(code, HEADER)[0]
    assert (
        "sid_frequency_delta_t"
        not in rewrite(code.replace("saved_frequency", "saved_pulse_width"), HEADER)[0]
    )


def test_changed_lane():
    """Reject saved indices with intervening mutations."""
    code = CODE.replace("uint16_t v2=", "++i; uint16_t v2=")
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_mixed_index_widths(tmp_path):
    """One role may require several distinct, collision-free type spellings."""
    code = """#include "lift.h"
void narrow(uint8_t i){
    uint8_t v1=i+1;
    uint16_t v2=((uint16_t)rows2_freq_hi[v1]<<8)|rows2_freq_lo[v1];
    sink=v2;
}
void wide(uint16_t i){
    uint16_t v1=i+1;
    uint16_t v2=((uint16_t)rows2_freq_hi[v1]<<8)|rows2_freq_lo[v1];
    sink=v2;
}
"""
    header = HEADER + "#define sid_frequency_index_t taken\n"
    result, declarations, stats = rewrite(code, header)
    assert "sid_frequency_index_t_2 frequency_index=i+1" in result
    assert stats["types"]["sid_frequency_index_t_2"] == "uint8_t"
    assert stats["types"]["sid_frequency_index_t_3"] == "uint16_t"
    assert_expansion(tmp_path, (code, header), (result, declarations, stats))


@pytest.mark.parametrize(
    "width,expr,role",
    [
        (
            "uint16_t",
            "(voice_frequency_lo[i] | ((uint16_t)voice_frequency_hi[i]<<8)) + step + carry",
            "frequency_word",
        ),
        (
            "uint16_t",
            "(voice_frequency_lo[i] | ((uint16_t)voice_frequency_hi[i]<<8)) - (step + carry)",
            "frequency_word",
        ),
        ("uint8_t", "step + voice_frequency_lo[i]", "frequency_lo"),
    ],
)
def test_inline_update(tmp_path, width, expr, role):
    """An inline sum and carry can feed a split writeback."""
    code = f"""#include "lift.h"
void play(uint8_t i, uint16_t step, uint8_t carry){{
    {width} v1={expr};
    voice_frequency_lo[i]=v1;
}}
"""
    result = rewrite(code, HEADER)
    assert result[2]["types"] == {f"sid_{role}_t": width}
    assert_expansion(tmp_path, (code, HEADER), result)
    other = code.replace("lo[i]=v1", "lo[0]=v1")
    assert rewrite(other, HEADER)[0] == other
