# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Recovery of bounded cursor loops and their exit decisions."""

import pytest
from pycparser import c_ast as c

from c_clearly.census import Unit
from sidlifter.recovery.machines import analyze

HEADER = """static unsigned char pos, other;
static const unsigned char data[3];
void use(unsigned char);
"""
SPLIT = """static int step(void) {
    if (pos == 3) { pos = 0; return 1; }
    use(data[pos]);
    pos++;
    return 0;
}
void tick(void) {
    for (;;) { if (step()) return; }
}
"""
LOCAL = """void tick(void) {
    for (;;) {
        if (pos == 3) { pos = 0; break; }
        use(data[pos]);
        pos++;
    }
}
"""


def parse(tmp_path, body):
    """Build a unit with a persistent position and a separate reset target."""
    path = tmp_path / "traversal.c"
    path.write_text(HEADER + body, encoding="utf-8")
    return Unit(path)


@pytest.mark.parametrize("body,writer", [(SPLIT, "step"), (LOCAL, "tick")])
def test_traversal(tmp_path, body, writer):
    """A reset ends the traversal while every successful advance repeats it."""
    unit = parse(tmp_path, body)
    report = analyze(unit)
    assert len(report["traversals"]) == 1
    row = report["traversals"][0]
    assert (row["function"], row["caller"], row["cell"]) == (writer, "tick", "pos")
    assert (row["restart"], row["limit"], row["stride"]) == (0, 3, 1)
    graphs = {f.decl.name: unit.flow(f).cfg for f in unit.functions}
    guard = graphs[writer].nodes[row["guard"]]
    decision = graphs["tick"].nodes[row["decision"]]
    assert isinstance(guard, c.BinaryOp) and guard.op == "=="
    if writer == "tick":
        assert decision is guard
        assert report["conditions"] == 1
    else:
        assert isinstance(decision, c.FuncCall) and decision.name.name == writer
        assert report["conditions"] >= 2


@pytest.mark.parametrize(
    "original,replacement",
    [
        ("for (;;) { if (step()) return; }", "if (step()) return;"),
        ("return 0;", "return 1;"),
        ("if (step())", "if (!step())"),
        ("pos = 0;", "other = 0;"),
    ],
)
def test_disconnected_exit(tmp_path, original, replacement):
    """Reject decisions that fail to repeat advances and exit on the matching reset."""
    unit = parse(tmp_path, SPLIT.replace(original, replacement))
    assert not analyze(unit)["traversals"]


@pytest.mark.parametrize(
    "change", ["pos += 2;", "pos--;", "if(other) return 0; pos++;"]
)
def test_inconsistent_advance(tmp_path, change):
    """An early return or a stride that misses the stop prevents a bounded walk."""
    assert not analyze(parse(tmp_path, SPLIT.replace("pos++;", change)))["traversals"]


def test_reverse_stride(tmp_path):
    """Reach zero in two reverse steps and test the return explicitly."""
    code = (
        SPLIT.replace("pos == 3", "pos == 0")
        .replace("pos = 0", "pos = 4")
        .replace("pos++;", "pos-=2;")
        .replace("if (step())", "if (step()!=0)")
        .replace("use(data[pos])", "use(data[pos/2])")
    )
    row = analyze(parse(tmp_path, code))["traversals"][0]
    assert row["iterations_from_restart"] == 2 and row["stride"] == -2


def test_bare_counter(tmp_path):
    """A bounded counter needs an indexed access to qualify."""
    assert not analyze(parse(tmp_path, LOCAL.replace("use(data[pos]);", "")))[
        "traversals"
    ]


def test_mutation_in_driver(tmp_path):
    """A caller that resets the position before re-entry breaks progress."""
    code = SPLIT.replace("if (step()) return;", "if (step()) return; pos=0;")
    assert not analyze(parse(tmp_path, code))["traversals"]
