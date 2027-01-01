"""Whole-unit provenance, conflicts, loops and storage preservation."""

import pytest
from expanded_c import assert_expansion
from sidlifter.recovery.global_roles import rewrite

HEADER = """#include <stdint.h>
#define C0_LEN 256
extern uint8_t C0[C0_LEN];
#define array0 (C0 + 4)
#define array1 ((uint8_t *)(C0 + 4))
#define array2 (C0 + 5)
#define column_c0_0a(i) C0[10+(i)]
void io_write(uint16_t a,uint8_t v);
"""
CODE = """#include "lift.h"
#define SID_V_FREQ_LO(k) (0xD400 + 7 * (k))
uint8_t S_A;
static uint8_t rv0;
uint8_t V2_f02[3];
static uint8_t fetch(uint8_t i){return V2_f02[i];}
static void send(uint8_t i,uint8_t x){io_write(SID_V_FREQ_LO(0)+i,x);}
void update(uint8_t i){
  S_A=rows1_col1[i];
  rv0=S_A;
  S_A=rv0;
  V2_f02[i]=rv0;
  uint8_t v4=fetch(i);
  send(i,v4);
}
"""


@pytest.mark.parametrize("host", [False, True])
def test_external_identity(tmp_path, host):
    """Preserve linker symbols and prefer a SID use over table provenance."""
    out, header, stats = rewrite(CODE, HEADER)
    assert "uint8_t stored_frequency_lo;" in out
    assert "static uint8_t result_frequency_lo;" in out
    assert len(stats["aliases"]) == 3
    assert {v["role"] for v in stats["evidence"].values()} == {"frequency_lo"}
    assert_expansion(tmp_path, (CODE, HEADER), (out, header, stats), host)


@pytest.mark.parametrize(
    "body",
    [
        "io_write(0xD400,array0[i]);io_write(0xD401,array1[i]);",
        "S_A=rows1_col1[i];S_A=rows1_col2[i];",
        "uint8_t v2=S_A;v2++;io_write(0xD400,v2);",
        "uint8_t v2=S_A;escape(&v2);io_write(0xD400,v2);",
        "uint8_t S_A=0;io_write(0xD400,S_A);",
        "io_write(0xD400,C0[i]);",
        "uint8_t v2=S_A;S_A=9;S_A=v2-1;if(v2==1)return;",
        "S_A=S_B;S_B=S_A;",
    ],
)
def test_conflict_and_unknown(body):
    """No guess when flow is ambiguous, modified, escaped or unseeded."""
    code = "void f(uint8_t i){" + body + "}"
    assert rewrite(code, HEADER)[:2] == (code, HEADER)


def test_mask_and_snapshots():
    """Never conflate separately scoped local copies or adjacent byte views."""
    code = """void f(uint8_t i){
      uint8_t v1=array0[i];
      io_write(0xD404,v1&0xFE);
      array2[i]=read_stream2_field1(i);
    }
    void g(uint8_t i){
      uint8_t v1=column_c0_0a(i);
      io_write(0xD417,v1);
    }
    """
    out, _, stats = rewrite(code, HEADER)
    assert "stored_control_bits[i]" in out
    assert "stored_resonance_routing(i)" in out
    assert "stored_stream2_field1[i]" in out
    assert stats["locals"]["f"]["v1"] != stats["locals"]["g"]["v1"]


def test_timer_and_full_role():
    """A terminal test and a full register transfer corroborate independent roles."""
    code = """void update(void){
      uint8_t v3=S_A;
      S_A=v3-1;
      if(v3==1)return;
      io_write(0xD404,*state_c0_01|1);
      io_write(0xD404,*state_c0_01);
    }"""
    assert rewrite(code, HEADER)[2]["aliases"] == {
        "S_A": "stored_countdown",
        "state_c0_01": "stored_control",
    }


def test_provenance():
    """A named reader and its byte snapshot agree on the same field."""
    code = """void read(void){
      uint8_t rows3_value2=rows3_col2[0];
      S_F=rows3_value2;
      S_C=S_F;
    }"""
    stats = rewrite(code, HEADER)[2]
    assert stats["evidence"]["S_C"]["role"] == "rows3_col2"


def test_reload():
    """A countdown's supplier is a separate state role."""
    code = """void tick(void){
    uint8_t v1=S_1;
    S_1=v1-1;
    if(v1==1) S_1=S_2;
    }"""
    assert rewrite(code, HEADER)[2]["aliases"] == {
        "S_1": "stored_countdown",
        "S_2": "stored_countdown_source",
    }


def test_singleton():
    """The width declaration and every access must agree on one byte."""
    header = HEADER + "#define R2_LEN 1\n#define R2_ORG 0x80\n"
    code = "void f(void){io_write(0xD416,R2[(uint16_t)(0x80-R2_ORG)]);}"
    assert rewrite(code, header)[2]["aliases"] == {"R2": "stored_cutoff_hi"}
    for use in ("R2[1]", "R2[i]", "R2"):
        body = code + f"void g(void){{f1({use});}}"
        assert rewrite(body, header)[:2] == (body, header)


def test_packed_pulse():
    """Require both nibbles at matching voice destinations."""
    code = """void f(uint8_t i){
      uint8_t v1=array0[i];
      io_write(SID_V_PW_LO(0)+i,v1<<4);
      io_write(SID_V_PW_HI(0)+i,v1>>4);
    }"""
    assert rewrite(code, HEADER)[2]["aliases"] == {"array0": "stored_pulse_width_bits"}
    assert not rewrite(code.replace("PW_HI(0)", "PW_HI(1)"), HEADER)[2]["aliases"]


def test_register_conflict():
    """An explicit conflicting register source prevents a single role."""
    code = "void f(uint8_t i){S_A=voice_control[i];io_write(0xD416,S_A);}"
    result, _, stats = rewrite(code, HEADER)
    assert result == code and stats["evidence"]["S_A"]["role"] is None
