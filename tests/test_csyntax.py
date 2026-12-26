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
    assert all(map(csyntax.address_table, ("table_1f0c", "table_1f0c_2000")))
    assert not any(map(csyntax.address_table, ("table_1F0C", "table_1f", "table0")))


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


def test_lists():
    """Lists of integers, braced or not, are read whole or not at all."""
    assert csyntax.literals("{0x01, 2}, {3, 0x04}") == [1, 2, 3, 4]
    assert csyntax.literals("") == [] and csyntax.literals("1, K0") is None
    values = csyntax.integers("#define A 0x10\n#define B (A + 1)\n#define C 3\n")
    assert values == {"A": 16, "C": 3}


def test_variables():
    """Bytes defined at file scope by extent, not static, foreign, local or typed ones."""
    code = "uint8_t S_1 = 2, S_2;\nuint8_t V0_f1[3] = {0}, V0_f2[N];\n"
    code += "static uint8_t s[2];\nextern uint8_t e[2];\nuint16_t w;\n"
    code += "void f(void) { uint8_t v1[4]; }\nuint8_t *p = 0;\n"
    want = {"S_1": None, "S_2": None, "V0_f1": 3, "V0_f2": None}
    assert csyntax.variables(code) == want


def test_undefined():
    """Only the wanted arrays lose their data; their names and uses stay."""
    code = "static const uint8_t t1[] = {1, 2};\nstatic const uint8_t t2[] = {3};\n"
    want = code.replace("{1, 2}", "{}")
    assert csyntax.undefined(code, "t1".__eq__) == want


def test_declarations():
    """Members of structures, included files and line starts, each in order."""
    code = '#include <a.h>\n#include "b.h"\n#include "a.h"\n'
    code += "struct V0 { uint8_t f13; uint8_t f00; };\nstruct V0 V0[3];\n"
    assert csyntax.includes(code) == ["b.h", "a.h"]
    assert csyntax.structs(code) == {"V0": ["f13", "f00"]}
    assert csyntax.sized(code) == {"V0": ("struct V0", "3")}
    starts = csyntax.line_starts(code)
    assert [code[i : i + 3] for i in starts] == ["#in"] * 3 + ["str"] * 2 + [""]
