"""Synthetic switch dispatch and persistent selector tests."""

import re

import pytest
from expanded_c import assert_expansion
from recovery.modes import rewrite

HEADER = """#include <stdint.h>
#define C0_LEN 256
extern uint8_t C0[C0_LEN];
#define array1 (C0 + 4)
extern uint8_t saved_frequency_increment_lo[8];
extern uint8_t voice_frequency_lo[8];
"""
HANDLER = """#include "lift.h"
void handler(uint8_t i) {
  voice_frequency_lo[i] = voice_frequency_lo[i] + saved_frequency_increment_lo[i];
}
"""
WRITES = """void reset(uint8_t i) { array1[i] = 0; }
void start(uint8_t i) { array1[i] = 1; }
"""
DISPATCH = """void tick(uint8_t i) {
  switch (array1[i]) {
  case 0: break;
  case 1: handler(i); break;
  }
}
"""


@pytest.mark.parametrize("host", [False, True])
def test_frequency_mode(tmp_path, host):
    """The selected handler supplies a role while expanded syntax stays intact."""
    code = HANDLER + WRITES + DISPATCH
    result, header, stats = rewrite(code, HEADER)
    assert result != code
    names = set(re.findall(r"\w+", result)) - set(re.findall(r"\w+", code))
    assert any("frequency" in name.lower() for name in names)
    assert_expansion(tmp_path, (code, HEADER), (result, header, stats), host)


def test_read_only_selector():
    """A lookup with no persistent writes remains untouched."""
    code = HANDLER + DISPATCH
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_command_tag():
    """A decoded command dispatch remains untouched."""
    dispatch = DISPATCH.replace("uint8_t i)", "uint8_t i, uint8_t command_tag)")
    code = HANDLER + dispatch.replace("array1[i]", "command_tag")
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


FLAGS = """void update(uint8_t i, uint16_t base){
 array1[i]=c0_record(base,3);
 uint8_t v2=array1[i];
 if((v2 & 0x40)!=0){handler(i);array1[i]=0x80;return;}
 if(v2<0x80){return;}
 voice_frequency_lo[i]=voice_frequency_lo[i]-1;
 array1[i]=0x40;
}
"""


def test_flags():
    """Masked dispatch preserves other bits and distinguishes update direction."""
    result, header, stats = rewrite(HANDLER + FLAGS, HEADER)
    assert stats["states"]["array1"] == {
        64: "FREQUENCY_ADD_FLAG",
        128: "FREQUENCY_SUBTRACT_FLAG",
    }
    assert "read_frequency_mode(base)" in result
    assert "#define FREQUENCY_ADD_FLAG 0x40" in header
    assert stats["locals"]["update"]["v2"] == "frequency_mode_value"


@pytest.mark.parametrize(
    "before,after",
    [
        ("0x40)!=0", "0x41)!=0"),
        ("v2<0x80", "v2<0x7F"),
        ("v2<0x80", "i<0x80"),
        ("0x80;return;", "0x80;"),
        ("if(v2<0x80){return;}", ""),
        ("-1;", "+1;"),
    ],
)
def test_reject_uncertain_flags(before, after):
    """Distinct actions and both exits must be present."""
    code = HANDLER + FLAGS.replace(before, after)
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_default_and_comparison():
    """Name observed default transitions and leave unrelated literal uses alone."""
    source = HANDLER + WRITES + DISPATCH.replace("case 1:", "default:") + """
void f(uint8_t i){
 if(1==array1[i]) array1[i]=0;
 if(array1[i]==71) return;
}
"""
    result, _, _ = rewrite(source, HEADER)
    assert "FREQUENCY_ADD==frequency_mode[i]" in result
    assert "frequency_mode[i]==71" in result


def test_register():
    """Follow an unambiguous register destination through a scalar."""
    code = WRITES + DISPATCH.replace("handler(i);", "state_b3=state_b3+1;") + """
void write(void){io_write(0xD416,state_b3);}
"""
    assert rewrite(code, HEADER)[2]["aliases"]["array1"] == "cutoff_hi_mode"
    ambiguous = code + "void write2(void){io_write(0xD418,state_b3);}"
    assert rewrite(ambiguous, HEADER)[:2] == (ambiguous, HEADER)


def test_timer_gate():
    """Separate the countdown arm that clears a voice gate."""
    code = WRITES + DISPATCH.replace(
        "handler(i);",
        """{
    uint8_t v3=countdown[i];
    countdown[i]=v3-1;
    if(v3==1)io_write(0xD404,ctrl&0xFE);
    }""",
    )
    assert rewrite(code, HEADER)[2]["states"]["array1"][1] == "TIMER_COUNTDOWN_GATE_OFF"


@pytest.mark.parametrize(
    "bad",
    [
        "case 1: handler(i); voice_frequency_lo[i]=voice_frequency_lo[i]-1;break;",
        "case 1: case 2: handler(i);break;",
        "case 1: handler(i); case 2: break;",
        "case 1: noop();break;",
    ],
)
def test_unclear_case(bad):
    """Skip mixed handlers, fallthrough and unknown effects."""
    code = HANDLER + WRITES + DISPATCH.replace("case 1: handler(i); break;", bad)
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_conditional_break():
    """A break inside a predicate does not exclude case fallthrough."""
    code = (
        HANDLER
        + WRITES
        + DISPATCH.replace(
            "handler(i); break;", "handler(i); if(i){break;} case 2:break;"
        )
    )
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_alias_collision():
    """Two declared array views with one address require disambiguation."""
    header = HEADER + "#define array2 (C0 + 4)\n"
    code = HANDLER + WRITES + DISPATCH
    assert rewrite(code, header)[:2] == (code, header)


def test_mixed_literal_tokens():
    """Avoid changing literal spellings under macro expansion."""
    code = HANDLER + WRITES.replace("= 1;", "= 0x1;") + DISPATCH
    assert rewrite(code, HEADER)[:2] == (code, HEADER)
