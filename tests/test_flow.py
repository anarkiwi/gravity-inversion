"""sidlifter/irflow.py, sidlifter/flowgraph.py, sidlifter/flowsegment.py and sidlifter/condition.py:
value flow and def-use webs of a small C player, the segmentation's contractions and classes,
and the per-family runs."""

import json
import pathlib

import llvmlite.binding as llvm
import networkx as nx
import pytest

from sidlifter import (
    condition,
    irflow,
    tunetest,
    flowgraph,
    flowsegment,
)

PLAYER = """#include <stdint.h>
void io_write(uint16_t a, uint8_t v);
static const uint8_t tab[4] = {1, 2, 3, 4};
uint8_t t, pos;
static void voice(uint8_t k) {
  t = tab[(pos + k) & 3];
  io_write(0xD400 + 7 * k, t);
}
void cgen_init(uint8_t song) { pos = song; }
void cgen_play(void) {
  t = tab[pos & 3];
  io_write(0xD418, t);
  voice(1);
  pos = pos + 1;
}
"""


GATED = """#include <stdint.h>
void io_write(uint16_t a, uint8_t v);
uint8_t gate, n, pos;
static void hard(void) { io_write(0xD405, 0); }
void cgen_play(void) {
  if (gate) {
    io_write(0xD404, 0x41);
    hard();
  }
  gate = gate ^ 1;
  for (n = 3; n; n--)
    io_write(0xD401, n);
  pos = pos + 1;
}
"""


@pytest.fixture(name="player")
def fixture_player(tmp_path):
    """The small player's .c with an empty .h beside it."""
    return tunetest.write_c(tmp_path, PLAYER)


def test_control(tmp_path):
    """A flag's branch gates the write under it and the callee's write; the loop's exit test
    gates its body and its own decrement (the header is control dependent on itself), a
    control self-loop that makes no machine; the toggled flag is a machine gating both.
    """
    c = tunetest.write_c(tmp_path, GATED)
    g, _ = flowgraph.graph(c, entries=["cgen_play"], split=True)
    ctl = {(u, v) for u, v, k in g.edges(data="kind") if k == "control"}
    assert ctl == {
        ("gate+0", "SID+$04"),
        ("gate+0", "SID+$05"),
        ("n+0", "SID+$01"),
        ("n+0", "n+0"),
    }
    assert '"gate+0" -> "SID+$04" [style=dotted' in flowgraph.dot(g)
    q = flowsegment.segment(c)
    r = flowsegment.roles(q)
    assert r["gate+0"] == ("flag", [], [], ["adsr", "control"], [])
    assert r["n+0"] == ("modulator", ["freq"], [], ["freq"], [])
    loop = _g([("c", "c", "control")], {"c": "cell"})
    assert "c" not in flowsegment.machines(loop)


def test_webs(player):
    """A scratch cell is a web per store, but the store reaching play's end is the value
    kept between calls, the cell's own name; the position is fed from itself; init is
    outside play's graph."""
    g, s = flowgraph.graph(player, entries=["cgen_play"], split=True)
    lines = PLAYER.split("\n")
    t = sorted(n for n in g if n.startswith("t+0"))
    assert t[0] == "t+0" and len(t) == 2
    assert lines[int(t[1].split("@")[1]) - 1].strip() == "t = tab[pos & 3];"
    assert g.has_edge("pos+0", "pos+0")
    assert {n for n, k in g.nodes(data="kind") if k == "sid"} == {"SID+$00", "SID+$18"}
    assert not s["residual_calls"]


def test_units_link(player):
    """Two translation units named part.c link to the same graph as the whole player."""
    play = player.parent / "play" / "part.c"
    init = player.parent / "init" / "part.c"
    for unit in (play, init):
        unit.parent.mkdir()
    play.write_text(
        PLAYER.replace("void cgen_init(uint8_t song) { pos = song; }\n", "")
    )
    init.write_text(
        "#include <stdint.h>\nextern uint8_t pos;\n"
        "void cgen_init(uint8_t song) { pos = song; }\n"
    )
    whole, _ = flowgraph.graph(player)
    assert "t+0" in whole and not any("@" in n for n in whole)
    linked, _ = flowgraph.graph([play, init], header=player.with_suffix(".h"))
    assert set(linked.edges(data="kind")) == set(whole.edges(data="kind"))
    assert set(linked) == set(whole)


def test_segment(player):
    """Play's state machines: the position, the table it indexes, the registers written."""
    q = flowsegment.segment(player)
    assert sorted(n for n, k in q.nodes(data="kind") if k == "cell") == ["pos+0"]
    assert flowsegment.summary(q)["value_cycles"] == []
    assert flowsegment.roles(q) == {
        "pos+0": ("program", ["freq", "volume"], ["tab+0"], [], [])
    }
    assert irflow.bases(
        "@K4 = internal constant [2 x ptr] [ptr @C1, ptr getelementptr (i8, ptr @C1, i64 8)]\n"
        "@K5 = internal constant [2 x ptr] [ptr @C1, ptr @C2]\n"
    ) == {"K4": "C1"}
    dot = flowgraph.dot(q)
    assert '"pos+0" -> "tab+0" [style=dashed' in dot


def _g(edges, kinds):
    g = nx.MultiDiGraph()
    for n, k in kinds.items():
        g.add_node(n, kind=k)
    for u, v, k in edges:
        g.add_edge(u, v, key=k, kind=k, weight=1, witness=[k])
    return g


KINDS = {
    "song": "song",
    "a": "cell",
    "b": "cell",
    "SID+$00": "sid",
    "SID+$07": "sid",
    "SID+$01": "sid",
}


def test_feedback_layout_keeps_parallel_dependencies(tmp_path):
    """A feedback loop cannot have a consistent left-to-right node ranking."""
    g = _g([("a", "b", "value"), ("a", "b", "address")], KINDS)
    assert "rankdir=LR;" in flowgraph.dot(g)
    g.add_edge("b", "a", kind="control", weight=1)
    text = flowgraph.dot(g)
    assert "layout=sfdp" in text
    flowgraph.render(tmp_path / "feedback.dot", text, "svg")
    svg = (tmp_path / "feedback.svg").read_text(encoding="utf-8")
    assert svg.count('class="edge"') == 3
    assert svg.count('class="node"') == len(KINDS)


def test_classes_merge_voice_copies():
    """Copies feeding the same register of different voices share a class; a copy feeding
    another register does not."""
    g = _g([("song", "a", "value"), ("song", "b", "value")], KINDS)
    g.add_edges_from([("a", "SID+$00"), ("b", "SID+$07")], kind="value", weight=1)
    cls = flowsegment.classes(g)
    assert cls["a"] == cls["b"] and cls["SID+$00"] == cls["SID+$07"]
    g.remove_edge("b", "SID+$07")
    g.add_edge("b", "SID+$01", kind="value", weight=1)
    cls = flowsegment.classes(g)
    assert cls["a"] != cls["b"]
    g.remove_edge("b", "SID+$01")
    g.add_edges_from([("b", "SID+$07")], kind="value", weight=1)
    g.add_edges_from([("a", "SID+$00"), ("b", "SID+$07")], kind="control", weight=1)
    cls = flowsegment.classes(g)
    assert cls["a"] == cls["b"]
    g.remove_edge("b", "SID+$07", key=1)
    assert flowsegment.classes(g)["a"] != flowsegment.classes(g)["b"]
    xy = _g([], {"x": "cell", "y": "cell"})
    q = flowsegment.quotient(xy, flowsegment.classes(xy))
    assert sorted(q) == ["x, y (x2)"] and q.nodes["x, y (x2)"]["members"] == ["x", "y"]


def test_contractions():
    """Register cells and cells outside any cycle pass their sources on; an address through
    either edge stays an address, through a control edge a control; machines and song tables
    stay."""
    kinds = {
        "song": "song",
        "rv1+0@9": "cell",
        "m": "cell",
        "t": "cell",
        "SID+$00": "sid",
    }
    g = _g(
        [
            ("m", "m", "value"),
            ("m", "rv1+0@9", "value"),
            ("rv1+0@9", "song", "address"),
            ("song", "t", "value"),
            ("t", "SID+$00", "value"),
            ("m", "t", "control"),
        ],
        kinds,
    )
    r = flowsegment.registers(g)
    assert "rv1+0@9" not in r and r.has_edge("m", "song")
    assert flowsegment.edge_kinds(r, "m", "song") == {"address"}
    m = flowsegment.machines(r)
    assert set(m) == {"song", "m", "SID+$00"} and m.has_edge("song", "SID+$00")
    assert flowsegment.edge_kinds(m, "m", "SID+$00") == {"control"}
    assert flowsegment.edge_kinds(m, "song", "SID+$00") == {"value"}
    regs = _g([], {"SID+$15": "sid", "SID+$0E": "sid", "IO D418": "sid"})
    assert [flowsegment.role(regs, n) for n in regs] == ["sid+15", "voice+0", "sid"]


@pytest.mark.local_library
def test_tune_path():
    """A fixture name resolves under fixtures/, anything else under HVSC."""
    assert condition.tune_path("Emomyst.sid").parent.name == "fixtures"
    assert condition.tune_path("DEMOS/x.sid") == condition.HVSC / "DEMOS/x.sid"


@pytest.mark.local_library
def test_main(tmp_path, capsys):
    """Lift SID-Wizard without residual dispatch and render both graph views."""
    out = tmp_path / "condition"
    assert condition.main(["sidwizard", "--out", str(out), "--frames", "50"]) == 0
    row = json.loads((out / "sidwizard" / "row.json").read_text(encoding="utf-8"))
    assert not {"wr", "codechk"} & set(row["residual"])
    assert row["trace"] == "exact 50"
    assert (out / "sidwizard" / "machines.png").stat().st_size
    with pytest.raises(SystemExit):
        condition.main(["nosuch"])
    units = sorted(map(str, (out / "sidwizard").glob("gen_*.c")))
    assert {pathlib.Path(u).name for u in units} >= {"gen_play.c", "gen_host.c"}
    header = ["--header", str(out / "sidwizard" / "gen.h")]
    assert flowsegment.main([str(tmp_path / "seg"), *units, *header]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["nodes"]["sid"]
    psid = condition.tune_path("Emomyst.sid")
    assert flowgraph.main([str(psid), str(tmp_path / "g" / "flow")]) == 0
    assert (tmp_path / "g" / "flow.svg").stat().st_size


def test_roles():
    """A sequencer indexes a table and restarts another machine; a program indexes a table
    feeding registers; a modulator feeds registers itself; a timer feeds only machines; a
    flag feeds neither, gating by control only."""
    kinds = {"seq": "cell", "prog": "cell", "mod": "cell", "tim": "cell", "flg": "cell"}
    kinds.update({"order": "song", "wave": "song", "SID+$04": "sid", "SID+$09": "sid"})
    g = _g(
        [
            ("seq", "order", "address"),
            ("order", "prog", "value"),
            ("seq", "prog", "value"),
            ("prog", "wave", "address"),
            ("wave", "SID+$04", "value"),
            ("mod", "SID+$09", "value"),
            ("tim", "mod", "value"),
            ("tim", "SID+$04", "control"),
            ("flg", "mod", "control"),
            ("flg", "SID+$09", "control"),
        ],
        kinds,
    )
    r = flowsegment.roles(g)
    assert r["seq"] == ("sequencer", ["control"], ["order"], [], [])
    assert r["prog"] == ("program", ["control"], ["wave"], [], [])
    assert r["mod"] == ("modulator", ["pulse"], [], [], [])
    assert r["tim"] == ("timer", [], [], ["control"], [])
    assert r["flg"] == ("flag", [], [], ["pulse"], ["mod"])


HEAD = """#include <stdint.h>
void io_write(uint16_t a, uint8_t v);
uint8_t gate, a, b;
"""

#: Pairs of players doing the same thing in two shapes: a value chosen at a join and the
#: same values passed to a tail call; a tail run after both arms and its copies; a guarded
#: write and the same write in a callee.
SAME = [
    (
        "void cgen_play(void) { uint8_t v; if (gate) v = a; else v = b; io_write(0xD400, v); }",
        "static void put(uint8_t v) { io_write(0xD400, v); }\n"
        "void cgen_play(void) { if (gate) { put(a); return; } put(b); }",
    ),
    (
        "void cgen_play(void) { io_write(0xD404, gate ? 1 : 0); io_write(0xD418, a); }",
        "static void after(void) { io_write(0xD418, a); }\n"
        "void cgen_play(void) { if (gate) { io_write(0xD404, 1); after(); return; }\n"
        "  io_write(0xD404, 0); after(); }",
    ),
    (
        "void cgen_play(void) { if (gate) io_write(0xD403, a); io_write(0xD402, b); }",
        "static void maybe(void) { if (gate) io_write(0xD403, a); }\n"
        "void cgen_play(void) { maybe(); io_write(0xD402, b); }",
    ),
]


def _edges(tmp_path, body, name):
    d = tmp_path / name
    d.mkdir()
    g, _ = flowgraph.graph(tunetest.write_c(d, HEAD + body), entries=["cgen_play"])
    return set(g.edges(data="kind"))


@pytest.mark.parametrize("pair", SAME)
def test_shape_keeps_flow(tmp_path, pair):
    """Both shapes of each pair have the same value and control edges: a branch choosing a
    value or a call site gates what it chooses, and what runs on every path is gated by
    nothing."""
    one, two = (_edges(tmp_path, body, n) for n, body in zip("ab", pair))
    assert one == two
    assert ("gate+0", "SID+$18", "control") not in one
    assert ("gate+0", "SID+$02", "control") not in one


def test_selected_value_and_equal_status(tmp_path):
    """A value chosen by a branch is controlled by its condition; a status every path
    returns alike gates nothing after the call testing it."""
    got = _edges(tmp_path, SAME[0][0], "join")
    assert {("gate+0", "SID+$00", "control"), ("a+0", "SID+$00", "value")} <= got
    status = (
        "static uint8_t f(void) { if (gate) return 0; io_write(0xD401, 1); return 0; }\n"
        "void cgen_play(void) { if (f()) return; io_write(0xD402, a); }"
    )
    got = _edges(tmp_path, status, "status")
    assert ("gate+0", "SID+$01", "control") in got
    assert ("gate+0", "SID+$02", "control") not in got


def test_deciders_and_gates():
    """A branch decides a merge when its successors' gating expressions differ, even when
    each reaches both values by tests of its own; one whose successors reach the same test
    does not. A successor reaching no
    exit (a trap) neither gates nor is avoided."""
    succ = {
        "a": ["b", "c"],
        "b": ["x", "y"],
        "c": ["x", "y"],
        "x": [],
        "y": [],
        "d": [],
    }
    leaf = {("b", "x"): 1, ("b", "y"): 2, ("c", "x"): 2, ("c", "y"): 1}
    assert irflow.deciders(succ, {"a", "b", "c"}, lambda t, s: leaf.get((t, s))) == {
        "a",
        "b",
        "c",
    }
    join = {"a": ["m", "n"], "m": ["b"], "n": ["b"], "b": ["x", "y"], "x": [], "y": []}
    pick = {("b", "x"): 1, ("b", "y"): 2}
    assert irflow.deciders(join, {"a", "b"}, lambda t, s: pick.get((t, s))) == {"b"}
    blocks = {
        "e": ((), ["s", "trap"]),
        "s": ((), ["k", "r"]),
        "k": ((), ["r"]),
        "r": ((), []),
        "trap": ((), []),
    }
    gates = irflow.Gates(blocks, ["r"])
    assert gates.of(frozenset({"k"})) == {"s"}
    assert gates.of(frozenset({"s"})) == set()


@pytest.mark.parametrize(
    "child, body",
    [
        ("if (b) put();", "if (gate) child(); else child();"),
        ("if (b) put();", "child(); put();"),
        ("if (b) put();", "while (gate) { child(); gate--; }"),
        ("put();", "if (gate) child(); else put();"),
        ("if (b) put();", "if (gate) die(); child();"),
    ],
)
def test_control_summary(tmp_path, child, body):
    """Every copy of one effect shares a target, with a distinct continuation."""
    code = f"""
    static void put(void) {{ a++; io_write(0xD400, a); }}
    static void die(void) {{ for (;;) {{}} }}
    static void child(void) {{ {child} }}
    void cgen_play(void) {{ {body} }}
    """
    flow, _ = flowgraph.analyze(tunetest.write_c(tmp_path, HEAD + code))
    summaries = {}
    for fn in ("put", "die", "child", "cgen_play"):
        if fn in flow.cfg:
            summaries[fn] = flow.control_summary(fn, summaries)
    _, decisions = summaries["cgen_play"]
    expanded = flow.expanded_control("cgen_play")
    assert decisions == {t: gates for t, gates in expanded.items() if gates}


def test_recursive_control(tmp_path):
    """Recursive callees use the finite explicit context expansion."""
    code = """
    static void recurse(void) { if (gate) { a++; recurse(); } }
    void cgen_play(void) { recurse(); }
    """
    flow, _ = flowgraph.analyze(tunetest.write_c(tmp_path, HEAD + code))
    assert flow.control_summary("recurse", {}) is None
    assert any("recurse" in deps for deps in flow.control.values())


def test_control_operands():
    """A branch leads to its taken block first, a switch to its default; constants are
    signed at their own width."""
    module = llvm.parse_assembly("""define void @f(i1 %c, i8 %x) {
a:
  br i1 %c, label %b, label %d
b:
  %s = sext i8 %x to i32
  %n = add i32 %s, -2
  switch i8 %x, label %d [i8 1, label %b]
d:
  ret void
}""")
    (function,) = module.functions
    ends, succ, _ = irflow.control_graph(function)
    assert succ == {"a": ["b", "d"], "b": ["d", "b"], "d": []}
    add = list(list(function.blocks)[1].instructions)[1]
    # pylint: disable-next=protected-access
    assert irflow._constant({}, list(add.operands)[1]) == -2 and len(ends) == 3
