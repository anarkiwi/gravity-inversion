"""First-effect graphs for control and value feedback across play calls."""

import json

import pytest
from wayward_eagle.census import Unit

import stategraph
from recovery.stateflow import recover


def source(tmp_path, body, helpers=""):
    """Build a translation unit with independent static state."""
    path = tmp_path / "test.c"
    path.write_text(
        "typedef unsigned char byte;\n"
        "static byte mode, pos, phase, delta, slots[3], data[256];\n"
        "void use(byte);\n" + helpers + "\nvoid play(void){" + body + "}\n",
        encoding="ascii",
    )
    return path


def scan(path):
    """Select entry-recurrent cells."""
    return recover(Unit(path), "play")["state"]


def test_switch(tmp_path):
    """Dispatch alone can carry state even with no arithmetic self-edge."""
    path = source(
        tmp_path,
        """
    switch(mode){
      case 1: mode=2;break;
      case 2: if(delta)mode=1;break;
      default: break;
    }
    """,
    )
    stategraph.main([str(path), str(tmp_path), "--entry", "play"])
    report = json.loads((tmp_path / "state.json").read_bytes())
    (group,) = report["state"]
    assert [u["kind"] for u in group["updates"]] == ["select", "select"]
    (graph,) = group["graphs"]
    nodes = graph["nodes"]
    (start,) = graph["start"]
    arms = nodes[str(start)]["arms"]
    assert [a["label"] for a in arms] == ["case 1", "case 2", "default"]
    assert [nodes[str(a["targets"][0])]["kind"] for a in arms] == [
        "select",
        "guard",
        "hold",
    ]
    assert 'label="case 1"' in (tmp_path / "state.dot").read_text(encoding="utf8")


def test_remote(tmp_path):
    """Bind each constant lane and link caller guards to the helper."""
    path = source(
        tmp_path,
        "if(mode)step(0);step(1);",
        "void step(byte i){if(slots[i]==0)slots[i]=1;else slots[i]=0;}",
    )
    groups = scan(path)
    assert {g["lane"] for g in groups} == {0, 1}
    for group in groups:
        assert len(group["updates"]) == 2
        graph = next(g for g in group["graphs"] if g["function"] == "play")
        (call,) = [n for n in graph["nodes"].values() if n["kind"] == "call"]
        assert group["graphs"][call["callee"]]["function"] == "step"
        assert ("hold" in {n["kind"] for n in graph["nodes"].values()}) == (
            group["lane"] == 0
        )
    assert sum("style=dashed" in line for line in stategraph.diagram(groups)) == 2


@pytest.mark.parametrize(
    "body,kind",
    [
        ("phase=(phase+delta)&31;", "cyclic"),
        ("phase=(phase-1)%12;", "cyclic"),
        ("phase+=delta;", "accumulate"),
        ("byte old=phase;phase=delta+old;", "accumulate"),
        ("if(mode)mode=0;", "select"),
        ("if(1!=mode)mode=1;", "select"),
        ("pos++;", "step"),
        ("use(data[pos]);pos++;", "cursor"),
    ],
)
def test_feedback(tmp_path, body, kind):
    """Distinguish address feedback and explicitly bounded arithmetic."""
    (group,) = scan(source(tmp_path, body))
    assert group["updates"][0]["kind"] == kind


@pytest.mark.parametrize(
    "body",
    [
        "phase=(phase+delta)&10;",
        "phase=delta-phase;",
        "phase=0;phase+=delta;",
        "if(mode==1)delta=1;else delta=2;",
        "if(mode==1)use(delta);mode=1;",
        "if(delta)mode=1;",
        "mode^=delta;",
        "slots[delta]++;",
        "if(mode<3)mode=2;",
    ],
)
def test_unproven(tmp_path, body):
    """Unrelated conditions, clobbers and unbound indices give no witness."""
    assert not scan(source(tmp_path, body))


def test_missing_entry(tmp_path):
    """Avoid silently reporting an empty result on the wrong entry."""
    with pytest.raises(ValueError, match="missing entry"):
        recover(Unit(source(tmp_path, "pos++;")))


def test_countdown(tmp_path):
    """Expiry of a saved byte controls the next machine's advance."""
    path = source(tmp_path, "byte old=phase;phase=old-1;if(old!=1)return;pos++;")
    groups = {g["cell"]: g for g in scan(path)}
    assert groups["phase"]["updates"][0]["kind"] == "countdown"
    nodes = groups["pos"]["graphs"][0]["nodes"]
    (guard,) = [n for n in nodes.values() if n["kind"] == "guard"]
    assert guard["countdown"]["cell"] == "phase"
    assert [a["label"] for a in guard["arms"]] == ["true (waiting)", "false (expired)"]
