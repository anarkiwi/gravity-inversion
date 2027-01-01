"""Synthetic checks of structurally justified names."""

from sidlifter.recovery.index_flow import Flow
from sidlifter.recovery.layout_types import infer
from sidlifter.recovery.layout_locals import local_names

GLOBALS = """
uint8_t cursor[8];
uint8_t aux;
const uint8_t low[8]={0};
const uint8_t high[8]={0};
const uint8_t payload[256]={0};
"""
NAMES = {
    "cursor": "stream1_pos",
    "low": "rows2_addr_lo",
    "high": "rows2_addr_hi",
    "payload": "stream1_field1",
}


def named(body):
    """Analyze an independent input function with simple storage."""
    source = GLOBALS + body
    flow = Flow(source, infer(source, ""), "")
    flow.collect()
    return local_names(flow, NAMES)


def test_pointer_offset():
    """Match assembled addresses and evolving positions across a call."""
    roles = named("""
    static void step(uint8_t v1, uint8_t v2) {
        uint8_t v3=cursor[v1];
        uint16_t v4=((uint16_t)high[v2]<<8)|low[v2];
        uint8_t v5=payload[v4+v3];
        uint8_t v6=v3+2;
        cursor[v1]=v6;
        aux=v5;
    }
    void run(void) {step(0,aux);}
    """)
    assert roles["step"] == {
        "v1": "slot",
        "v2": "rows2_addr_index",
        "v3": "stream1_offset",
        "v4": "rows2_addr",
        "v5": "stream1_value1",
        "v6": "next_stream1_pos",
    }


def test_ambiguous():
    """Reject different origins, reversed words, shadowing and existing names."""
    assert not named("""
    void run(uint8_t arg) {
        uint8_t v2;
        if(arg) v2=low[arg]; else v2=high[arg];
        uint8_t v3=cursor[arg];
        uint8_t stream1_offset=arg;
        uint8_t v4=high[arg];
        uint8_t v5=high[arg];
        uint16_t v6=((uint16_t)low[arg]<<8)|high[arg];
        uint8_t v7=payload[arg]&7;
        uint8_t v8=low[arg];
        if(arg){uint8_t v8=cursor[arg]; aux=v8;}
        aux=stream1_offset+v2+v3+v4+v5+v6+v7;
    }
    """)


def test_helper_argument():
    """Index origins may arrive through a direct call."""
    roles = named("""
    static void load(uint8_t v1) {aux=payload[v1];}
    void run(void){load(cursor[2]);}
    """)
    assert roles["load"] == {"v1": "stream1_offset"}


def test_assignment():
    """Direct stores support a role for otherwise anonymous arguments."""
    roles = named("""
    void run(uint8_t v1) {cursor[1]=v1;}
    """)
    assert roles["run"] == {"v1": "new_stream1_pos"}
