"""Reaching definitions of mutable bytes at SID register writes."""

import pytest
from sidlifter.branchroles import rewrite

HEADER = """#include <stdint.h>
#define C0_LEN 256
extern uint8_t C0[C0_LEN];
#define array1 (C0 + 4)
#define array2 (C0 + 20)
void io_write(uint16_t a, uint8_t v);
"""
WRITE = "io_write(SID_V_FREQ_LO(0)+i,x);"


def aliases(body, parameters="uint8_t i, uint8_t flag", caller=""):
    """Return the inferred storage names in one synthetic update."""
    source = f"""#include "lift.h"
#define SID_V_FREQ_LO(k) (0xD400 + 7 * (k))
#define SID_V_FREQ_HI(k) (0xD401 + 7 * (k))
void update({parameters}) {{
  {body}
}}
{caller}
"""
    return rewrite(source, HEADER)[1]


@pytest.mark.parametrize(
    "body",
    [
        "uint8_t x; if(flag) x=array1[i]; else x=array2[i];",
        "uint8_t x=array1[i]; if(flag) x=array2[i];",
        "uint8_t x=array1[i]; while(flag) { x=array2[i]; flag--; }",
        "uint8_t x=array1[i]; if(flag) goto send; x=array2[i]; send:",
        "uint8_t x; switch(flag) { case 0: x=array1[i]; break; default: x=array2[i]; }",
    ],
    ids=["if-else", "if", "loop-exit", "goto", "switch"],
)
def test_join(body):
    """Both storage sources can supply the same register."""
    names = aliases(body + WRITE)
    assert set(names) == {"array1", "array2"}
    assert all("frequency_lo" in name for name in names.values())


def test_loop_backedge():
    """A later iteration can use the value stored after the first write."""
    body = "uint8_t x=array1[i]; while(flag) {" + WRITE + " x=array2[i]; flag--; }"
    assert set(aliases(body)) == {"array1", "array2"}


@pytest.mark.parametrize(
    "body",
    [
        "uint8_t x=array1[i]; x=array2[i];",
        "uint8_t x=array1[i]; if(flag) x=array2[i]; else x=0;",
        "uint8_t x=array1[i]; goto next; x=array1[i]; next: x=array2[i];",
        "uint8_t x; switch(flag) { case 0: x=array1[i]; default: x=array2[i]; }",
    ],
    ids=["overwrite", "both-branches", "goto-overwrite", "fallthrough"],
)
def test_killed_definition(body):
    """Only the final reaching array supplies the register."""
    assert aliases(body + WRITE) == {"array2": "stored_frequency_lo"}


def test_conflicting_uses():
    """The same value flowing to incompatible register roles stays anonymous."""
    body = "uint8_t x=array1[i]; if(flag) x=array2[i];"
    assert not aliases(body + WRITE + "io_write(SID_V_FREQ_HI(0)+i,x);")


def test_parameter_overwrite():
    """An overwritten parameter no longer transmits its caller's argument."""
    body = "x=array1[i];" + WRITE
    caller = "void tick(uint8_t i) { update(i,array2[i]); }"
    names = aliases(body, "uint8_t i, uint8_t x", caller)
    assert names == {"array1": "stored_frequency_lo"}


@pytest.mark.parametrize(
    "body",
    [
        "uint8_t *r=array1; *r=array2[i]; uint8_t x=0;",
        "uint8_t x=array1[i]; if((x=array2[i])) flag--;",
        "uint8_t x=array1[i]; do{x=array2[i];}while(flag); return;",
    ],
)
def test_exclusions(body):
    """Pointer stores, nested assignments and dead reads supply no evidence."""
    assert not aliases(body + WRITE)


def test_continue():
    """Continue skips the tail but still passes through the for update."""
    body = "uint8_t x=array1[i]; for(i=0;i<flag;i++){if(i)continue;x=array2[i];}"
    assert set(aliases(body + WRITE)) == {"array1", "array2"}


def test_argument():
    """Call order does not affect parameter flows."""
    body = "if(i)x=array1[i];" + WRITE
    caller = "void tick(uint8_t i) { update(i,array2[i]); }"
    assert set(aliases(body, "uint8_t i, uint8_t x", caller)) == {"array1", "array2"}


@pytest.mark.parametrize(
    "body",
    [
        "uint8_t x=array1[i]; escape(&(x));",
        "uint8_t x=array1[i]; (x)++;",
        "uint8_t x=array1[i]; (x)=0;",
        "uint8_t x=array1[i]; {uint8_t x=0; escape(x);}",
        "volatile uint8_t x=array1[i];",
    ],
)
def test_unsafe(body):
    """Never connect overwritten, escaped or ambiguous bytes."""
    assert not aliases(body + WRITE)


def test_bridge():
    """Follow a returned value across a caller and a later parameter definition."""
    code = """
    uint8_t fetch(uint8_t i){return array1[i];}
    void update(uint8_t i){send(fetch(i), i);}
    void send(uint8_t x, uint8_t i){
      if(i) x=array2[i];
      io_write(0xd404,x&1);
    }
    """
    assert rewrite(code, HEADER)[1] == {
        "array1": "stored_control_bits",
        "array2": "stored_control_bits_2",
    }


def test_reader():
    """Preserve reader evidence unless register roles disagree."""
    code = """
    void f(uint8_t i){
      S_A=read_stream2_field1(i);
      rv2=S_A;
      S_B=voice_control[i];
      io_write(0xd400,S_B);
    }
    """
    assert rewrite(code, HEADER)[1] == {
        "S_A": "stored_stream2_field1",
        "rv2": "result_stream2_field1",
    }
