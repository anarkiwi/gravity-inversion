"""Names, macros and arrays read from generated C's syntax."""

import json

import csyntax

CODE = """#include "lift.h"
/* v1 stays */
#define pos0 ((uint8_t *)(B0 + 4)) /* v1 */
#define cell_at(block, addr) block[(addr) - block##_ORG]
#define CGEN_STORAGE \\
  uint8_t B0[B0_LEN]; \\
  uint8_t R1[2];
struct V0 { uint8_t f00; };
void f1(void) { uint8_t v1 = pos0[0]; puts("v1"); v1: goto v1; }
"""


def test_names():
    """Macro bodies hold names; comments, strings and included files hold none."""
    found = csyntax.names(CODE)
    assert {"pos0", "B0", "B0_LEN", "R1", "block", "f00", "V0", "f1", "v1"} <= found
    assert not found & {"stays", "lift", "define", "goto"}
    assert "x" in csyntax.names("a", "x + 1")


def test_rename():
    """Whole names change, in macros and labels too, as text or bytes."""
    new = {"v1": "speed", "B0": "block0", "pos0": "row"}
    result = csyntax.rename(CODE, new)
    assert "#define row ((uint8_t *)(block0 + 4)) /* v1 */" in result
    assert "uint8_t block0[B0_LEN]" in result
    assert 'uint8_t speed = row[0]; puts("v1"); speed: goto speed;' in result
    assert csyntax.rename(CODE.encode(), new) == result.encode()
    assert csyntax.rename("v1 + é", {}) == "v1 + é"


def test_lifted_names():
    """The lifter's numbers and addresses are told apart from words."""
    assert csyntax.numbered("v12", "c", "v") and csyntax.numbered("O3", "O")
    assert not any(csyntax.numbered(n, "v") for n in ("v", "v1_2", "rv1", "12"))
    assert csyntax.addressed("V0_f13", "V") and csyntax.addressed("S_1F", "S")
    assert not any(csyntax.addressed(n, "S") for n in ("S_", "S", "S_xy", "T_1"))


def test_state_arrays(tmp_path):
    """The lift's own list decides, and only without one the numbered name."""
    lift = tmp_path / "lift.c"
    assert csyntax.lifted_arrays(lift) is None
    assert csyntax.state_array("array12") and not csyntax.state_array("pos0")
    info = tmp_path / "info.json"
    info.write_text(json.dumps({"arrays": {"pos0": 4096}}), encoding="utf8")
    arrays = csyntax.lifted_arrays(lift)
    assert csyntax.state_array("pos0", arrays)
    assert not csyntax.state_array("array12", arrays)
    info.write_text("{}", encoding="utf8")
    assert csyntax.lifted_arrays(lift) is None


def test_macros():
    """Parameters, bodies on one line and the last definition; `defines` keeps the plain."""
    found = csyntax.macros(CODE, "#define pos0 8\n")
    assert found["pos0"] == csyntax.Macro(None, "8")
    assert found["cell_at"] == (("block", "addr"), "block[(addr) - block##_ORG]")
    assert found["CGEN_STORAGE"].body.split() == ["uint8_t", "B0[B0_LEN];"] + [
        "uint8_t",
        "R1[2];",
    ]
    assert csyntax.defines(CODE).keys() == {"pos0", "CGEN_STORAGE"}
    assert csyntax.blocks(CODE) == {"B0"}
    assert csyntax.sized(CODE)["R1"] == ("uint8_t", "2")


def test_redefine():
    """Only the named macros change, continued bodies whole."""
    result = csyntax.redefine(CODE, {"CGEN_STORAGE": " 1", "cell_at": "(a) a"})
    assert "#define CGEN_STORAGE 1\nstruct V0" in result
    assert "#define cell_at(a) a\n" in result
    assert csyntax.redefine(CODE, {}) == CODE


def test_literals():
    """Integers as C spells them; a macro body that is no expression has no tree."""
    assert [csyntax.integer(s) for s in ("0x1F", "12", "0")] == [31, 12, 0]
    assert not any(map(csyntax.integer, ("x1", "", "1 + 2", "1_0", "12u", "012")))
    assert csyntax.numbers("{{1, 0x02}, {K, 3}}") == [1, 2, 3]
    assert csyntax.expression("a + 1").type == "binary_expression"
    assert csyntax.expression("uint8_t B0[B0_LEN]; int x") is None
