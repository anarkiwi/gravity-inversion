"""End-to-end reading pairs and C64 view selection."""

from types import SimpleNamespace

import pytest

import reading
from recovery import pipeline
from recovery.check_layout_c import fingerprint


@pytest.mark.parametrize("stem", ["example", "example_play"])
def test_generated_pair(tmp_path, stem):
    """Recover a persistent byte cursor and a typed table in both unit layouts."""
    path = tmp_path / (stem + ".c")
    header = tmp_path / "example.h"
    original = """#include "example.h"
CGEN_STORAGE
static const uint8_t table1[256]={0};
void cgen_play(void) {
  uint8_t v1 = array1[0];
  array1[0] = v1 + 1;
  sink = table1[v1];
}
"""
    declarations = (
        "#include <stdint.h>\n#define CGEN_STORAGE\nextern uint8_t array1[8],sink;\n"
    )
    path.write_text(original, encoding="ascii")
    header.write_text(declarations, encoding="ascii")
    result = reading.emit(path)
    view = result.read_text(encoding="ascii")
    assert "rows1_col1[rows1_index]" in view
    assert "stored_up_counter[0]++" in view
    assert "#define stored_up_counter array1" in (
        result.parent / header.name
    ).read_text(encoding="ascii")
    assert path.read_text(encoding="ascii") == original
    assert header.read_text(encoding="ascii") == declarations
    assert fingerprint(result, {}, True) == fingerprint(result, {}, False)


@pytest.mark.parametrize("match", [True, False])
def test_view_selection(monkeypatch, match):
    """Reject differing objects and fall back to the original if every mode differs."""
    source = '#include "lift.h"\nCGEN_STORAGE\nvoid f(uint8_t i){R0[4]+=R0[8+i];}\n'
    header = "#include <stdint.h>\n#define R0_LEN 512\n#define CGEN_STORAGE uint8_t R0[R0_LEN];\n"
    site = SimpleNamespace(cls="raw-memory", detail="R0 reference")
    monkeypatch.setattr(pipeline, "census", lambda *_: SimpleNamespace(sites=[site]))

    def compile_view(path, target):
        assert target
        data = path.read_text(encoding="ascii")
        return (
            b"ok"
            if data == source or (match and "static uint8_t" not in data)
            else b"changed"
        )

    monkeypatch.setattr(pipeline, "object_bytes", compile_view)
    result, selection = pipeline.views(source, header, "lift.h", True)
    if match:
        assert selection["mode"] == "accessors" and "#define column_r0_08" in result
    else:
        assert selection["mode"] == "unchanged" and result == source


def test_view_acceptance(monkeypatch):
    """An accepting run decides each mode in place of object identity."""
    source = '#include "lift.h"\nCGEN_STORAGE\nvoid f(uint8_t i){R0[4]+=R0[8+i];}\n'
    header = "#include <stdint.h>\n#define R0_LEN 512\n#define CGEN_STORAGE uint8_t R0[R0_LEN];\n"
    site = SimpleNamespace(cls="raw-memory", detail="R0 reference")
    monkeypatch.setattr(pipeline, "census", lambda *_: SimpleNamespace(sites=[site]))
    monkeypatch.setattr(pipeline, "object_bytes", lambda *_: b"never equal")
    offered = []

    def accept(result, _):
        offered.append(result)
        return len(offered) > 1

    result, selection = pipeline.views(source, header, "lift.h", True, accept)
    assert selection["mode"] == "rows" and result == offered[1]
    assert "static uint8_t *const column_r0_08" in offered[0]
    assert "r0_row(idx)->column_r0_08" in result and "*state_r0_04+=" in result
    refused = pipeline.views(source, header, "lift.h", True, lambda *_: False)
    assert refused == (source, {"mode": "unchanged"})


def test_view_blocks(monkeypatch):
    """A refused whole selection keeps the blocks whose own views pass."""
    source = (
        '#include "lift.h"\nCGEN_STORAGE\n'
        "void f(uint8_t i){R0[4]+=R0[8+i];R1[4]+=R1[8+i];}\n"
    )
    header = (
        "#include <stdint.h>\n#define R0_LEN 512\n#define R1_LEN 512\n"
        "#define CGEN_STORAGE uint8_t R0[R0_LEN]; uint8_t R1[R1_LEN];\n"
    )
    sites = [
        SimpleNamespace(cls="raw-memory", detail=name + " reference")
        for name in ("R0", "R1")
    ]
    monkeypatch.setattr(pipeline, "census", lambda *_: SimpleNamespace(sites=sites))
    result, selection = pipeline.views(
        source, header, "lift.h", True, lambda text, _: "&R1[" not in text
    )
    assert selection["mode"] == "both"
    assert selection["blocks"] == {"R0": "both", "R1": "accessors"}
    assert "column_r0_08[i]" in result and "&R1[" not in result
    assert "#define column_r1_08(idx) R1[8+(idx)]" in result
    assert "#define state_r1_04 R1[4]" in result


def test_cells_follow_local_names():
    """Cells run again once locals are named, so those names can be evidence."""
    labels = [label for label, _ in pipeline.stages("lift.h", False)]
    assert labels.index("cells") < labels.index("local_names")
    assert labels[-2:] == ["cells_after_locals", "record_views"]


def test_records_never_add_raw_memory(monkeypatch):
    """Typed records are kept only while no more raw subscripts are counted."""
    counts = {"old": ["R0"], "new": ["R0", "R0"]}
    monkeypatch.setattr(
        pipeline.record_views, "rewrite", lambda *_: ("new", "h", {"sites": {"R0": 1}})
    )
    monkeypatch.setattr(pipeline, "raw", lambda _, source, *__: (None, counts[source]))
    assert pipeline.records("old", "h", "lift.h") == (
        "old",
        "h",
        {"sites": {}, "refused": {"R0": 1}},
    )
    counts["new"] = []
    assert pipeline.records("old", "h", "lift.h")[0] == "new"


def test_unproven_sums_are_a_fallback(monkeypatch):
    """A refused view of a proven byte sum is offered again through its conversion."""
    source = (
        '#include "lift.h"\nCGEN_STORAGE\n'
        "static void g(uint8_t x){R0[(uint16_t)((uint8_t)(0x20 + x) + 2)]++;}\n"
        "void f(void){g(0);g(7);}\n"
    )
    header = "#include <stdint.h>\n#define R0_LEN 512\n#define CGEN_STORAGE uint8_t R0[R0_LEN];\n"
    site = SimpleNamespace(cls="raw-memory", detail="R0 reference")
    monkeypatch.setattr(pipeline, "census", lambda *_: SimpleNamespace(sites=[site]))
    offered = []

    def accept(result, _):
        offered.append(result)
        return "column_r0_22" not in result

    result, selection = pipeline.views(source, header, "lift.h", True, accept)
    assert "column_r0_22[x]++" in offered[0] and len(offered) == 3
    assert selection["blocks"] == {"R0": "both"}
    assert "column_r0_02[(uint8_t)(0x20 + x)]++" in result


def test_cells_run_until_settled(monkeypatch):
    """The cell pass repeats while it still changes the pair, and stops on a cycle."""
    steps = {"a": "b", "b": "c", "c": "c", "x": "y", "y": "x"}
    monkeypatch.setattr(
        pipeline.cells, "rewrite", lambda s, h: (steps[s], h, {"from": s})
    )
    assert pipeline.settled("a", "h") == ("c", "h", {"from": "a"})
    assert pipeline.settled("x", "h")[0] == "x"
