"""Scoped byte roles across SID outputs, helper calls and reader returns."""

import pytest
from expanded_c import assert_expansion
from sidlifter.recovery.branch_roles import rewrite

HEADER = """#include <stdint.h>
extern uint8_t rows1_col2[3];
void io_write(uint16_t address, uint8_t value);
"""


@pytest.mark.parametrize("var", ["v1", "v37"])
def test_helper_chain(tmp_path, var):
    """An argument and a returned byte carry the same origin and SID use."""
    code = f"""#include "lift.h"
static uint8_t fetch(void) {{
    uint8_t {var} = rows1_col2[0];
    return {var};
}}
static void send(uint8_t {var}) {{
    io_write(0xD400, {var});
}}
void play(void) {{
    uint8_t {var} = fetch();
    send({var});
}}
"""
    result = rewrite(code, HEADER)
    out, _, stats = result
    for fn in ("fetch", "send", "play"):
        evidence = stats["local_evidence"][fn][var]
        assert evidence["role"] == "frequency_lo"
        assert evidence["uses"] == [("frequency_lo", 7)]
        assert evidence["origins"] == [("rows1_col2", 3)]
        assert stats["locals"][fn][var] == "frequency_lo_value"
    assert var not in out
    assert_expansion(tmp_path, (code, HEADER), result)


def test_ambiguous_parameter():
    """Keep both conflicting consumers in the report and leave the name alone."""
    code = """void send(uint8_t v1) {
    io_write(0xD400, v1);
    io_write(0xD401, v1);
}
"""
    out, _, stats = rewrite(code, HEADER)
    evidence = stats["local_evidence"]["send"]["v1"]
    assert evidence["role"] is None
    assert set(evidence["uses"]) == {("frequency_lo", 2), ("frequency_hi", 3)}
    assert not stats["locals"]
    assert out == code


def test_scope_and_collision(tmp_path):
    """Independent functions can assign different roles to the same spelling."""
    code = """#include "lift.h"
void low(uint8_t v1, uint8_t frequency_lo_value) {
    io_write(0xD400, v1);
    io_write(0xD400, frequency_lo_value);
}
void high(uint8_t v1) {
    io_write(0xD401, v1);
}
"""
    result = rewrite(code, HEADER)
    assert result[2]["locals"] == {
        "low": {"v1": "frequency_lo_value_2"},
        "high": {"v1": "frequency_hi_value"},
    }
    assert_expansion(tmp_path, (code, HEADER), result)


def test_fallthrough():
    """An annotated fallthrough preserves the binding on the following case."""
    code = """#include "lift.h"
void play(uint8_t i) {
    uint8_t v1 = rows1_col2[0];
    switch (i) {
    case 1:
        io_write(0xD400, v1);
        __attribute__((fallthrough));
    case 2:
        io_write(0xD400, v1);
    }
}
"""
    result = rewrite(code, HEADER)
    assert "__attribute__((fallthrough));" in result[0]
    assert result[0].count("frequency_lo_value") == 3
    restored = result[0].replace("frequency_lo_value", "v1")
    assert "".join(restored.split()) == "".join(code.split())
