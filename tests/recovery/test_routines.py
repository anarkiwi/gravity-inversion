"""Reading aliases for direct helper effects, with unchanged compiler symbols."""

import pytest
from expanded_c import assert_expansion

from sidlifter import reading
from sidlifter.recovery.routines import rewrite

HEADER = """#ifndef LIFT_H
#define LIFT_H
#include <stdint.h>
#define sid_frequency_word_t uint16_t
extern uint8_t stored_frequency_lo[3],stored_frequency_hi[3];
void io_write(uint16_t, uint8_t);
#endif
"""


@pytest.mark.parametrize("host", [True, False])
def test_scoped_aliases(tmp_path, host):
    """Preserve both declarations and unrelated parameter bindings."""
    code = """#include "lift.h"
static void f1_update_3(uint8_t);
static void f1_update_3(uint8_t i) {
    stored_frequency_hi[i] = 1;
}
static void f2(uint8_t i) { stored_frequency_hi[i] = 2; }
void call(void (*f1_update_3)(uint8_t)) { f1_update_3(0); }
void cgen_play(void) { f1_update_3(0); f2(1); }
"""
    header = HEADER + "#define reset_frequency_hi unavailable\n"
    result, definitions, stats = rewrite(code, header)
    assert result.count("reset_frequency_hi_2(") == 3
    assert "void (*f1_update_3)(uint8_t)) { f1_update_3(0);" in result
    assert "#define reset_frequency_hi_3 f2" in definitions
    assert stats["evidence"]["f1_update_3"] == {
        "action": "reset_frequency_hi",
        "lines": [4],
    }
    assert_expansion(tmp_path, (code, header), (result, definitions, stats), host)


@pytest.mark.parametrize(
    "operation,action",
    [
        ("+ delta + carry", "add_frequency"),
        ("- (delta + carry)", "subtract_frequency"),
        ("+ delta", "add_frequency"),
    ],
)
def test_direction(tmp_path, operation, action):
    """A split word update has a known direction only on matching lanes."""
    code = f"""#include "lift.h"
static void f1_update_7(uint8_t i, uint16_t delta, uint8_t carry){{
    sid_frequency_word_t frequency_word =
        (stored_frequency_lo[i] | ((uint16_t)stored_frequency_hi[i] << 8)) {operation};
    stored_frequency_lo[i] = frequency_word;
}}
void cgen_play(void){{f1_update_7(0,3,0);}}
"""
    result, definitions, stats = rewrite(code, HEADER)
    assert stats["aliases"] == {"f1_update_7": action}
    assert f"{action}(0,3,0)" in result
    assert_expansion(tmp_path, (code, HEADER), (result, definitions, stats))
    changed = code.replace("lo[i] =", "lo[0] =")
    assert rewrite(changed, HEADER)[2]["aliases"] == {
        "f1_update_7": "update_frequency_lo"
    }


@pytest.mark.parametrize(
    "destinations,action",
    [
        (["0xD402", "0xD403"], "write_pulse_width"),
        (["0xD405", "0xD406"], "write_envelope"),
        (["0xD400", "0xD404"], "write_voice_registers"),
        (["0xD415", "0xD418"], "write_filter_registers"),
        (["SID_V_FREQ_LO(0)+i", "SID_V_FREQ_HI(0)+i"], "write_frequency"),
    ],
)
def test_sid(tmp_path, destinations, action):
    """The combination of register destinations determines the output name."""
    writes = "".join(f"io_write({dest},0);" for dest in destinations)
    code = f"""#include "lift.h"
#define SID_V_FREQ_LO(k) (0xD400 + 7 * (k))
#define SID_V_FREQ_HI(k) (0xD401 + 7 * (k))
static void cgen_play_write_io(uint8_t i){{{writes}}}
"""
    result = rewrite(code, HEADER)
    assert result[2]["aliases"] == {"cgen_play_write_io": action}
    assert_expansion(tmp_path, (code, HEADER), result)


@pytest.mark.parametrize(
    "code",
    [
        "static void f1(uint8_t stored_control){stored_control=0;}",
        "static void f1(void){stored_control=1;countdown=2;}",
        "static void f1(void){io_write(0xD404,1);io_write(0xD416,0);}",
        "static void f1(void){io_write(0xD404,1);io_write(unknown,0);}",
        "void f1(void){stored_control=0;}",
        "static void set_control(void){stored_control=0;}",
    ],
)
def test_unproven(code):
    """Leave shadowed, ambiguous, public and hand-named functions alone."""
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_stringified_call(tmp_path):
    """A call name embedded in a macro argument may be observed before expansion."""
    code = """#include "lift.h"
#define STRING(x) #x
static void f1(void) {
    uint8_t value=3;
    stored_frequency_lo[0]=value;
}
const char *describe(void) { return STRING((f1())); }
"""
    result = rewrite(code, HEADER)
    assert "static void reset_frequency_lo(" in result[0]
    assert "STRING((f1()))" in result[0]
    assert_expansion(tmp_path, (code, HEADER), result)


def test_reading_pair(tmp_path):
    """Alias definitions remain visible after the reading copy's final annotation."""
    source = tmp_path / "lift.c"
    source.write_text(
        '#include "lift.h"\n'
        "static void f1_update_7(uint8_t i){io_write(0xD400,i);io_write(0xD401,i+1);}\n"
        "void cgen_play(void){f1_update_7(0); }\n",
        encoding="ascii",
    )
    source.with_suffix(".h").write_text(HEADER, encoding="ascii")
    target = reading.emit(source)
    assert "write_frequency(0)" in target.read_text(encoding="ascii")
    assert "#define write_frequency f1_update_7" in target.with_suffix(".h").read_text(
        encoding="ascii"
    )
    assert "f1_update_7(0)" in source.read_text(encoding="ascii")
