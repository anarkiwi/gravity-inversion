"""Machine roles of persistent cells, with unchanged compiler symbols."""

import pytest
from expanded_c import assert_expansion

from sidlifter.recovery import cells, routines

PLAYER_HEADER = """#ifndef LIFT_H
#define LIFT_H
#include <stdint.h>
#define K_12 0x05
#define W_20 0xD40B
#define C0_LEN 8
#define C0_ORG 0x1000
#define C0_INIT 0x00, 0x07, 0x0E, 0x01, 0x02, 0x03, 0x04, 0x05
#define CGEN_STORAGE uint8_t C0[C0_LEN] = {C0_INIT};
#define table1_ORG 0x1000
#define table1_LEN 3
#define table1 ((const uint8_t *)(C0 + (table1_ORG - C0_ORG)))
#define array2_ORG 0x1003
#define array2_LEN 3
#define array2 ((uint8_t *)(C0 + (array2_ORG - C0_ORG)))
#define stored_frequency_lo V0_f01
extern uint8_t V0_f01[3];
void io_write(uint16_t, uint8_t);
void trap(uint16_t);
#endif
"""
PLAYER = """#include "lift.h"
CGEN_STORAGE
enum { S_14_ADC = 0x69, S_14_SBC = 0xE9 };
uint8_t S_10 = 0;
uint8_t S_11 = 3;
uint8_t S_13[3];
uint8_t S_14 = S_14_ADC;
uint8_t S_15[3];
uint8_t V0_f01[3];
static void f1(uint8_t v1, uint8_t v2) {
  uint8_t c3;
  uint8_t v4;
  if (S_14 == S_14_ADC) {
    v4 = stored_frequency_lo[v1] + S_15[v1];
    c3 = v4 < S_15[v1];
  } else {
    v4 = stored_frequency_lo[v1] - S_15[v1];
    c3 = 0;
  }
  stored_frequency_lo[v1] = v4;
  io_write(0xD400 + v2, v4);
  io_write(0xD401 + v2, S_13[v1] + c3);
}
static void f2(void) { trap(0x2E); }
static void f3(uint8_t v1) {
  io_write(0xD404 + table1[v1], 0);
  io_write(W_20, 8);
}
void cgen_play(void) {
  if (S_10 == 0x80) {
    f3(0);
    return;
  }
  if (S_10 == 0x40) {
    S_10 = 0x80;
    f2();
  }
  uint8_t v1 = S_11;
  S_11 = v1 - 1;
  if (v1 == 1) {
    S_11 = K_12;
    for (uint8_t v2 = 0; v2 < 3; v2++) {
      f1(v2, table1[v2]);
    }
    io_write(0xD418, 15);
  }
}
"""
STREAM_HEADER = """#ifndef LIFT_H
#define LIFT_H
#include <stdint.h>
#define B0_LEN 64
#define B0_INIT 0
#define CGEN_STORAGE uint8_t B0[B0_LEN] = {B0_INIT};
#define O0_1_ORG 0x2000
#define O0_1 ((const uint8_t *)(B0 + 0))
#define O0_2_ORG 0x2001
#define O0_2 ((const uint8_t *)(B0 + 1))
#define O0_3_ORG 0x2002
#define O0_3 ((const uint8_t *)(B0 + 2))
#define O0_4_ORG 0x2001
#define O0_4 ((const uint8_t *)(B0 + 1))
#define O0_5_ORG 0x2003
#define O0_5 ((const uint8_t *)(B0 + 3))
#define read_stream1_field1(addr) O0_1[(uint16_t)((addr) - O0_1_ORG)]
extern uint8_t stream1_base_lo[3], stream1_base_hi[3], stored_countdown[3];
extern uint8_t rows5_pos[3], rows5_addr_lo[8], rows5_addr_hi[8];
void io_write(uint16_t, uint8_t);
#endif
"""
STREAM = """#include "lift.h"
CGEN_STORAGE
uint8_t V1_f00[3];
uint8_t R0[2];
uint8_t S_30, S_31;
static void f1(uint8_t v1) {
  uint16_t v2 = ((uint16_t)stream1_base_hi[v1] << 8) | stream1_base_lo[v1];
  uint8_t v3 = read_stream1_field1(v2);
  if (v3 == 0x82) {
    stored_countdown[v1] = O0_2[(uint16_t)(1 + v2 - O0_2_ORG)];
    V1_f00[v1] = O0_3[(uint16_t)(2 + v2 - O0_3_ORG)];
    S_31 = O0_5[(uint16_t)(3 + v2 - O0_5_ORG)];
    return;
  }
  stream1_base_lo[v1] = O0_4[(uint16_t)(1 + v2 - O0_4_ORG)];
}
static void f2(uint8_t v1) {
  uint8_t v5 = rows5_pos[v1];
  if (rows5_addr_hi[v5] == 0) {
    v5 = rows5_addr_lo[v5];
  }
  R0[1] = rows5_addr_hi[v5];
  R0[0] = rows5_addr_lo[v5];
  rows5_pos[v1] = v5 + 1;
  S_30 = read_stream1_field1(R0[0] | ((uint16_t)R0[1] << 8));
}
static void f3(uint8_t v1, uint8_t v2) {
  stream1_base_lo[v2] = rows5_addr_lo[v1];
  stream1_base_hi[v2] = rows5_addr_hi[v1];
}
static void f4(uint8_t v1) {
  uint8_t v2 = stored_countdown[v1];
  if (v2 == 0) {
    goto L1;
  }
  stored_countdown[v1] = v2 - 1;
  return;
L1:;
  stored_countdown[v1] = V1_f00[v1];
  io_write(0xD404, S_30);
}
void cgen_play(void) {
  for (uint8_t v1 = 0; v1 < 3; v1++) {
    f1(v1);
    f2(v1);
    f3(v1, v1);
    f4(v1);
  }
}
"""


@pytest.mark.parametrize("host", [True, False])
def test_player_machines(tmp_path, host):
    """Transitions, guards and consumers select each role and its state values."""
    source, header, stats = cells.rewrite(PLAYER, PLAYER_HEADER)
    assert stats["aliases"] == {
        "S_10": "play_mode",
        "S_11": "countdown",
        "K_12": "countdown_reload",
        "S_14": "frequency_flag",
        "S_14_ADC": "frequency_flag_ADC",
        "S_14_SBC": "frequency_flag_SBC",
        "S_15": "frequency_lo_offset",
        "W_20": "SID_V2_CONTROL",
    }
    assert stats["locals"] == {"f1": {"c3": "carry"}}
    machines = stats["machines"]
    assert machines["play_mode"]["role"] == "mode"
    assert machines["play_mode"]["values"] == [64, 128]
    assert machines["play_mode"]["states"] == {
        "PLAY_MODE_TRAP_0X2E": 64,
        "PLAY_MODE_WRITE_CONTROL": 128,
    }
    assert machines["countdown"]["transitions"] == {"step": 1, "set": 1}
    assert "if (play_mode == PLAY_MODE_WRITE_CONTROL) {" in source
    assert "play_mode = PLAY_MODE_WRITE_CONTROL;" in source
    assert "countdown = countdown_reload;" in source
    assert "uint8_t S_13[3];" in source
    assert "#define PLAY_MODE_TRAP_0X2E 0x40" in header
    assert_expansion(tmp_path, (PLAYER, PLAYER_HEADER), (source, header, stats), host)


def test_routine_actions():
    """Helpers take the register group or the single machine they step."""
    source, header, _ = cells.rewrite(PLAYER, PLAYER_HEADER)
    _, _, stats = routines.rewrite(source, header)
    assert stats["aliases"] == {
        "f1": "write_frequency",
        "f2": "trap_0x2e",
        "f3": "write_control",
    }


def test_unproven_lane():
    """A register offset from mutable storage identifies no voice register."""
    code = PLAYER.replace("table1[", "array2[")
    source, header, stats = cells.rewrite(code, PLAYER_HEADER)
    assert stats["aliases"]["S_14"] == "frequency_lo_flag"
    assert not routines.rewrite(source, header)[2]["aliases"].keys() & {"f1", "f3"}


def test_stored_lane_table():
    """A view that play stores into no longer proves its initial bytes."""
    code = PLAYER.replace("uint8_t v1 = S_11;", "table1[0] = 7;\n  uint8_t v1 = S_11;")
    names = cells.rewrite(code, PLAYER_HEADER)[2]["aliases"]
    assert names["S_14"] == "frequency_lo_flag"


@pytest.mark.parametrize("host", [True, False])
def test_stream_cursor(tmp_path, host):
    """Operands take the cursor and consumer; word halves take the stream."""
    source, header, stats = cells.rewrite(STREAM, STREAM_HEADER)
    names = stats["aliases"]
    assert names["O0_2"] == "stream1_countdown"
    assert names["O0_3"] == "stream1_countdown_2"
    assert names["O0_4"] == "stream1_redirect_lo"
    assert names["O0_5"] == "stream1_operand3"
    assert names["S_31"] == "stored_stream1_operand3"
    assert names["O0_2_ORG"] == "stream1_countdown_ORG"
    assert names["V1_f00"] == "countdown_source"
    assert names["R0[0]"] == "stored_rows5_addr_lo"
    assert names["R0[1]"] == "stored_rows5_addr_hi"
    assert names["S_30"] == "stored_control"
    assert stats["machines"]["stream1_countdown"]["role"] == "table"
    assert "stored_rows5_addr_hi = rows5_addr_hi[v5];" in source
    assert_expansion(tmp_path, (STREAM, STREAM_HEADER), (source, header, stats), host)
    result, _, stats = routines.rewrite(source, header)
    assert stats["aliases"]["f2"] == "advance_rows5_pos"
    assert stats["aliases"]["f3"] == "load_stream1_base"
    assert stats["locals"] == {"f4": {"L1": "write_control"}}
    assert "goto write_control;" in result and "write_control:;" in result


def test_word_halves():
    """Bytes joined into one address take the stream that address reads."""
    code = STREAM.replace("R0[1] = rows5_addr_hi[v5];", "R0[1] = v5 >> 1;")
    code = code.replace("R0[0] = rows5_addr_lo[v5];", "R0[0] = v5 << 1;")
    names = cells.rewrite(code, STREAM_HEADER)[2]["aliases"]
    assert names["R0[0]"] == "stream1_base_lo_2"
    assert names["R0[1]"] == "stream1_base_hi_2"


def test_exclusive_arms():
    """A value assigned in one arm does not reach a store in the other."""
    code = """#include "lift.h"
uint8_t S_1, S_2;
void cgen_play(uint8_t a) {
  uint8_t v1;
  if (a) {
    v1 = S_1;
  } else {
    v1 = S_2;
    stored_countdown[0] = v1;
  }
}
"""
    names = cells.rewrite(code, STREAM_HEADER)[2]["aliases"]
    assert names == {"S_2": "countdown_source"}


def test_conflicting_evidence():
    """A cell feeding two registers keeps its generated name."""
    code = """#include "lift.h"
uint8_t S_1;
void cgen_play(void) {
  io_write(0xD404, S_1);
  io_write(0xD405, S_1);
}
"""
    assert cells.rewrite(code, STREAM_HEADER)[:2] == (code, STREAM_HEADER)


def test_compared_and_indexed_constants():
    """A constant takes the one named value it bounds, matches or is indexed by."""
    header = COMPARED_HEADER
    code = COMPARED
    names = cells.rewrite(code, header)[2]["aliases"]
    assert names["K_1"] == "rows5_pos_match"
    assert names["K_2"] == "rows5_pos_limit"
    assert names["W_3"] == "rows5_pos_table_org"
    assert not names.keys() & {"W_4", "K_5"}
    read = COMPARED.replace("W_4 + S_1", "W_4 + (v1 >> 1)")
    assert "W_4" not in cells.rewrite(read, COMPARED_HEADER)[2]["aliases"]


COMPARED_HEADER = STREAM_HEADER.replace(
    "#define B0_LEN 64",
    "#define B0_LEN 64\n#define B0_ORG 0x2000\n#define K_1 9\n#define K_2 4\n"
    "#define W_3 0x2010\n#define W_4 0x2020\n#define K_5 7",
)
COMPARED = """#include "lift.h"
CGEN_STORAGE
uint8_t S_1;
void cgen_play(uint8_t v1) {
  uint8_t new_rows5_pos = rows5_pos[0] + 1;
  if (new_rows5_pos == K_1 || rows5_pos[1] > K_2 || v1 < K_5) {
    S_1 = B0[(uint16_t)(W_3 + rows5_pos[0] - B0_ORG)];
    S_1 = B0[(uint16_t)(W_4 + S_1 - B0_ORG)];
  }
}
"""


def test_repeated_carries_and_generic_accessors():
    """Two carries in one function stay distinct; a bounds macro names nothing."""
    code = """#include "lift.h"
#define CGEN_IX(block, index, size) block[index]
uint8_t S_1, S_2;
void cgen_play(uint8_t v1) {
  uint8_t c1 = v1 < 3;
  uint8_t c2 = v1 < 9;
  stored_countdown[0] = S_1 + c1;
  stored_countdown[1] = CGEN_IX(rows5_addr_lo, S_2, 8) + c2;
}
"""
    result, _, stats = cells.rewrite(code, STREAM_HEADER)
    assert stats["locals"] == {"cgen_play": {"c1": "carry", "c2": "carry_2"}}
    assert "S_2" not in stats["aliases"]
    assert "CGEN_IX(rows5_addr_lo, S_2, 8) + carry_2" in result
    stored = code.replace("stored_countdown[1] =", "S_2 =")
    names = cells.rewrite(stored, STREAM_HEADER)[2]["aliases"]
    assert not any("CGEN_IX" in name for name in names.values())


def test_first_use_in_macro_argument():
    """A source cell passed to an accessor keeps its generated spelling."""
    code = """#include "lift.h"
uint8_t S_1, S_2;
void cgen_play(void) {
  stored_countdown[0] = read_stream1_field1(S_1);
  stored_countdown[1] = S_2;
}
"""
    assert cells.rewrite(code, STREAM_HEADER)[2]["aliases"] == {
        "S_2": "countdown_source"
    }
