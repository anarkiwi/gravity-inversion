"""Nonmusical fixtures verify the automatic C representation and ABI."""

import subprocess
import pytest
from sidlifter.recovery.check_layout_c import fingerprint, check
from sidlifter.recovery.layout_rewrite import rewrite, run, rename, unique, scoped
from sidlifter.recovery.index_flow import Flow
from sidlifter.recovery.layout_types import infer

HEADER = """#ifndef LIFT_H
#define LIFT_H
#include <stdint.h>
#define O0_0_ORG 65535
#define O0_0_LEN 2
#define O0_0 ((const uint8_t *)(bytes + 0))
#define O0_1_ORG 65535
#define O0_1_LEN 2
#define O0_1 ((const uint8_t *)(bytes + 0))
#endif
"""
SOURCE = """#include "lift.h"
uint8_t bytes[2]={17,42};
uint8_t array0[2]={0,1};
static const uint8_t table1[2]={255,255};
static const uint8_t table2[2]={255,255};
static uint8_t get(uint8_t v1){
 uint16_t v2=((uint16_t)table2[v1] << 8) | table1[v1];
 uint8_t v3=array0[v1];
 uint8_t v4=O0_0[(uint16_t)(v2+v3-O0_0_ORG)];
 array0[v1]=v3+1;
 if(v3) return O0_1[(uint16_t)((uint16_t)(v2+v3)-O0_1_ORG)];
 return v4;
}
int main(void) {
 return get(1)!=42 || get(0)!=17 || array0[0]!=1 || array0[1]!=2;
}
"""


def execute(path):
    """Exercise address wrapping, independent slots and identical storage."""
    exe = path.with_suffix(".bin")
    subprocess.run(["gcc", "-Wall", "-Werror", "-O2", path, "-o", exe], check=True)
    subprocess.run([exe], check=True)
    return subprocess.check_output(["nm", "-g", exe], text=True)


def test_reader(tmp_path):
    """The named reader must preserve a wrapped 16-bit address."""
    folder = tmp_path / "case"
    folder.mkdir()
    (folder / "lift.c").write_text(SOURCE, encoding="ascii")
    (folder / "lift.h").write_text(HEADER, encoding="ascii")
    out = tmp_path / "out"
    run(tmp_path, out)
    rewritten = out / "case/lift.c"
    code = rewritten.read_text(encoding="ascii")
    assert "load_stream1_addr(" in code
    assert "read_stream1_field" in code
    assert "stream1_pos[" in code
    assert "array0" in execute(rewritten)
    assert check(tmp_path, out) == []


def test_no_shadow():
    """Keep macro namespaces, strings and unrelated declarations intact."""
    assert rename('/* a */ "a" a // a', {"a": "b"}) == '/* a */ "a" b // a'
    assert unique("row", {"row", "row_2"}) == "row_3"
    flow = Flow(SOURCE, infer(SOURCE, HEADER), HEADER)
    with pytest.raises(ValueError):
        scoped(SOURCE, flow, {"get": {"v2": "v3"}})
    untouched = "int main(void){return 0;}"
    assert rewrite(untouched, "")[:2] == (untouched, "")


def test_side_effect():
    """Do not combine word loads with different operands."""
    src = SOURCE.replace("table2[v1]", "table2[1-v1]")
    code, _, _ = rewrite(src, HEADER)
    assert "load_stream" not in code


def test_foreign_origin():
    """A different view's origin is not a valid address conversion."""
    code, _, _ = rewrite(SOURCE.replace("v3-O0_0_ORG", "v3-O0_1_ORG"), HEADER)
    assert "read_stream1_field1(" not in code


def test_syntax_changes(tmp_path):
    """Compare actual post-expansion operations with the same bindings."""
    source = tmp_path / "lift.c"
    header = tmp_path / "lift.h"
    header.write_text(HEADER, encoding="ascii")
    source.write_text(SOURCE, encoding="ascii")
    expected = fingerprint(source, {}, True)
    body, hdr, names = rewrite(SOURCE, HEADER)
    source.write_text(body, encoding="ascii")
    header.write_text(hdr, encoding="ascii")
    assert expected == fingerprint(source, names["locals"], True)
    header.write_text(hdr.replace("(addr) -", "(addr) +"), encoding="ascii")
    assert expected != fingerprint(source, names["locals"], True)
