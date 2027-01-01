"""Require agreement across reaching definitions before renaming a mutable byte."""

import pytest
from expanded_c import assert_expansion
from sidlifter.recovery.branch_roles import rewrite

HEADER = """#include <stdint.h>
extern uint8_t rows1_col1[3], rows1_col2[3];
void io_write(uint16_t address, uint8_t value);
"""


@pytest.mark.parametrize("host", [True, False])
def test_guarded_selection(tmp_path, host):
    """Two producers join at one register through a helper parameter."""
    code = """#include "lift.h"
static void send(uint8_t x) {io_write(0xD404, x);}
void play(uint8_t i) {
    uint8_t v1;
    if (i) v1 = rows1_col1[i];
    else v1 = rows1_col2[i];
    send(v1);
}
"""
    result = rewrite(code, HEADER)
    stats = result[2]
    assert stats["locals"]["play"] == {"v1": "control_value"}
    data = stats["local_evidence"]["play"]["v1"]
    assert [v["line"] for v in data["definitions"]] == [5, 6]
    assert data["origins"] == [("rows1_col1", 5), ("rows1_col2", 6)]
    assert data["uses"] == [("control", 2)]
    assert_expansion(tmp_path, (code, HEADER), result, host)


@pytest.mark.parametrize(
    "decl, update",
    [
        ("uint8_t v2 = 0;", "while (i--) v2++;"),
        ("uint8_t v2 = 0;", "if(i) v2 += 3;"),
        ("uint8_t v2 = 0;", "if(i) v2 = v2 + 3;"),
    ],
)
def test_guarded_update(decl, update):
    """The initial and updated values independently reach the same register."""
    code = f"void f(uint8_t i){{{decl}{update}io_write(0xD400,v2);}}"
    out, _, stats = rewrite(code, HEADER)
    assert stats["locals"]["f"]["v2"] == "frequency_lo_value"
    assert "v2" not in out


def test_parameter_conflict():
    """Retain separate evidence for reused parameter storage."""
    code = "void f(uint8_t v1){io_write(0xD400,v1);v1=0;io_write(0xD401,v1);}"
    out, _, stats = rewrite(code, HEADER)
    data = stats["local_evidence"]["f"]["v1"]
    assert data["role"] is None
    assert [d["role"] for d in data["definitions"]] == ["frequency_lo", "frequency_hi"]
    assert out == code


@pytest.mark.parametrize(
    "body",
    [
        "uint8_t v2 = 1; v2=3;",
        "uint8_t v2; if(i) v2=3;",
        "uint8_t v2; v2++;",
        "uint8_t v2 = 1; if(i) escape(&v2); v2=3;",
        "uint8_t v2 = 1; if(i && ++v2) return;",
        "uint8_t v2 = 1; if(i) return; else goto done; v2=3; done:;",
    ],
)
def test_unsupported(body):
    """Unknown, escaped, conditional and unreachable definitions block renaming."""
    code = f"void f(uint8_t i){{{body}io_write(0xD400,v2);}}"
    assert rewrite(code, HEADER)[0] == code


def test_outer_reference():
    """A use after the declaring block denotes an outer object."""
    code = """uint8_t v1;
void play(uint8_t i){
    if(i){
        uint8_t v1=0;
        if(i>1)v1=3;
        io_write(0xD400,v1);
    }
    io_write(0xD400,v1);
}"""
    assert rewrite(code, HEADER)[0] == code
