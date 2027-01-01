"""First-effect graphs for control and value feedback across play calls."""

import json

import pytest
from c_clearly.census import Unit

from sidlifter import stategraph
from sidlifter.recovery.stateflow import recover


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
    dot = (tmp_path / "state.dot").read_text(encoding="utf8")
    assert 'label="case 1"' in dot and 'label="mode [mode]"' in dot
    assert report["machines"]["mode"]["transitions"] == {"set": 2}
    assert report["machines"]["mode"]["values"] == [1, 2]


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


def _only(nodes, kind):
    (node,) = [n for n in nodes.values() if n["kind"] == kind]
    return node


@pytest.mark.parametrize(
    "body",
    [
        "phase--;if(phase==0)phase=delta;",
        "phase--;if(!phase)phase=delta;",
        "phase--;if(0!=phase)return;phase=delta;",
        "byte old=phase;if(old==0)return;phase=old-1;if(old==1)phase=delta;",
    ],
)
def test_timer_paths(tmp_path, body):
    """Expiry reloads and waiting continues after a visible decrement."""
    (group,) = scan(source(tmp_path, body))
    (graph,) = group["graphs"]
    nodes = graph["nodes"]
    step = _only(nodes, "countdown")
    guard = nodes[step["next"][0]]
    timer = guard["countdown"]
    arms = guard["arms"]
    assert nodes[arms[timer["expired"]]["targets"][0]] == _only(nodes, "reload")
    assert nodes[arms[timer["waiting"]]["targets"][0]]["kind"] == "return"
    assert _only(nodes, "reload")["source"] == "phase=delta"


def test_helper_continuations(tmp_path):
    """Two calls share a body and resume at distinct sites including a loop."""
    path = source(
        tmp_path,
        "step(1);slots[1]=data[delta];do{step(1);}while(mode);slots[1]=0;",
        "void step(byte i){slots[i]++;slots[i]+=delta;}",
    )
    (group,) = scan(path)
    caller, helper = group["graphs"]
    assert helper["function"] == "step"
    steps = helper["nodes"]
    assert steps[_only(steps, "step")["next"][0]] == _only(steps, "accumulate")
    nodes = caller["nodes"]
    first = nodes[caller["start"][0]]
    load = nodes[first["next"][0]]
    again = load["next"][0]
    assert first["callee"] == nodes[again]["callee"] == 1
    assert load["kind"] == "load"
    arms = nodes[nodes[again]["next"][0]]["arms"]
    assert arms[0]["targets"] == [again]
    assert nodes[arms[1]["targets"][0]]["value"] == 0
    dot = list(stategraph.diagram([group]))
    assert sum("after return" in line for line in dot) == 2
    assert dot[-2:] == ["}", "}"]


def test_alias_barrier(tmp_path):
    """A dynamic write stays unknown, while subsequent exact stores remain visible."""
    path = source(tmp_path, "slots[1]++;slots[delta]=0;slots[1]=mode;slots[0]=7;")
    (group,) = scan(path)
    nodes = group["graphs"][0]["nodes"]
    barrier = _only(nodes, "other write")
    assert barrier["source"] == "slots[delta]=0"
    assert nodes[barrier["next"][0]]["source"] == "slots[1]=mode"
    assert not any(n.get("source") == "slots[0]=7" for n in nodes.values())


def test_redirect(tmp_path):
    """Keep the statement and lookup operand separate for indirect transfers."""
    (group,) = scan(source(tmp_path, "pos++;pos=data[pos];"))
    redirect = _only(group["graphs"][0]["nodes"], "redirect")
    assert redirect["source"] == "pos=data[pos]"
    assert redirect["operand"] == "data[pos]"


def test_filter(tmp_path):
    """Filter only the diagram and reject an absent lane."""
    path = source(tmp_path, "slots[0]++;slots[1]++;pos++;")
    args = [str(path), str(tmp_path), "--entry", "play", "--cell", "slots[0]", "--lane"]
    stategraph.main(args + ["0"])
    assert len(json.loads((tmp_path / "state.json").read_bytes())["state"]) == 3
    dot = (tmp_path / "state.dot").read_text(encoding="utf8")
    assert "slots[0]" in dot and "slots[1]" not in dot and "pos++" not in dot
    with pytest.raises(SystemExit):
        stategraph.main(args + ["1"])


def test_mixed_returns(tmp_path):
    """An early return before the step holds, and a return after the step commits."""
    (group,) = scan(source(tmp_path, "if(mode)return;pos++;if(delta)return;pos=0;"))
    (graph,) = group["graphs"]
    nodes = graph["nodes"]
    first = nodes[graph["start"][0]]
    second = nodes[_only(nodes, "step")["next"][0]]
    assert nodes[first["arms"][0]["targets"][0]]["kind"] == "hold"
    assert nodes[second["arms"][0]["targets"][0]]["kind"] == "return"


def test_terminal_and_retry(tmp_path):
    """Distinguish a future entry sentinel from a reset with an immediate back edge."""
    path = source(
        tmp_path, "if(pos==255)return;byte x=data[pos];if(x==8)pos=255;else pos++;"
    )
    (group,) = scan(path)
    nodes = group["graphs"][0]["nodes"]
    terminal = _only(nodes, "terminate")
    assert nodes[terminal["guard"]]["source"] == "pos==255"
    assert terminal["value"] == 255
    assert group["effects"] == {"terminate": 1, "cursor": 1}
    (group,) = scan(source(tmp_path, "while(data[pos]==17)pos=0; pos+=2;"))
    nodes = group["graphs"][0]["nodes"]
    reset = _only(nodes, "restart")
    assert reset["retry"] and nodes[reset["next"][0]]["kind"] == "guard"
    assert any("next tick" in line for line in stategraph.diagram([group]))


def test_reload_barrier(tmp_path):
    """An intervening helper store consumes the expiry edge."""
    path = source(
        tmp_path,
        "phase--;if(!phase){clear();phase=delta;}",
        "void clear(void){phase=0;}",
    )
    (group,) = scan(path)
    assert group["effects"] == {"countdown": 1, "restart": 1, "replace": 1}


@pytest.mark.parametrize("op,branch", [("||", 1), ("&&", 0)])
def test_embedded_update(tmp_path, op, branch):
    """Only the evaluating arm enters the comma expression and resumes its test."""
    path = source(
        tmp_path, f"pos++;byte old=pos;if(mode {op} (pos=old+1,old!=255))pos=0;"
    )
    (group,) = scan(path)
    (graph,) = group["graphs"]
    nodes = graph["nodes"]
    first = nodes[graph["start"][0]]
    gate = nodes[first["next"][0]]
    assert gate["source"] == "mode"
    step = nodes[gate["arms"][branch]["targets"][0]]
    assert step["stride"] == 1 and step["source"] == "pos=old+1"
    trailing = nodes[step["next"][0]]
    assert trailing["source"] == "old!=255"
    assert trailing["arms"][1 - branch] == gate["arms"][1 - branch]
    assert nodes[trailing["arms"][0]["targets"][0]]["kind"] == "restart"


def test_saved_decrement(tmp_path):
    """A post-decrement used to initialize a local is an unconditional effect."""
    (group,) = scan(source(tmp_path, "pos++;byte old=pos--;use(old);"))
    assert group["effects"] == {"step": 2}
