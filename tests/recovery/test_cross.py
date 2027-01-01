# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Cross-function cursor witnesses from repeated C entry points."""

import pytest

from c_clearly.census import Unit
from sidlifter.recovery.machines import analyze

HEADER = """typedef unsigned char byte;
static const byte data[256];
static byte pos, slots[8];
void use(byte);
"""

SIBLINGS = """static void read_slot(byte lane) { use(data[slots[lane]]); }
static void step_slot(byte slot) { slots[slot] += 2; }
"""


def scan(tmp_path, body):
    """Read the same translation unit for the caller and its callees."""
    source = tmp_path / "cross.c"
    source.write_text(HEADER + body, encoding="utf-8")
    return analyze(Unit(source))


@pytest.mark.parametrize(
    "body,reader,writer,order",
    [
        ("read_pos(); pos++;", "read_pos", "tick", "after"),
        ("pos++; read_pos();", "read_pos", "tick", "before"),
        ("use(data[pos]); step();", "tick", "step", "after"),
    ],
)
def test_scalar(tmp_path, body, reader, writer, order):
    """Either side of the call boundary can own the persistent advance."""
    report = scan(
        tmp_path,
        "static void read_pos(void) { use(data[pos]); }\n"
        "static void step(void) { pos++; }\n"
        f"void tick(void) {{ {body} }}\n",
    )
    assert len(report["machines"]) == 1
    row = report["machines"][0]
    assert (row["function"], row["cell"]) == (writer, "pos")
    event = next(e for e in row["transitions"] if e["kind"] == "consume")
    assert (event["function"], event["order"]) == (reader, order)
    callee = writer if reader == "tick" else reader
    assert [(c["function"], c["callee"], c["line"]) for c in event["calls"]] == [
        ("tick", callee, 7)
    ]


def test_siblings(tmp_path):
    """Formal names can differ when the caller passes the same lane."""
    report = scan(
        tmp_path,
        SIBLINGS + "void tick(byte ch) {\n read_slot(ch);\n step_slot(ch);\n}\n",
    )
    assert len(report["machines"]) == 1
    row = report["machines"][0]
    assert row["function"] == "step_slot"
    event = next(e for e in row["transitions"] if e["kind"] == "consume")
    assert event["function"] == "read_slot" and event["order"] == "after"
    assert {(c["function"], c["callee"], c["line"]) for c in event["calls"]} == {
        ("tick", "read_slot", 8),
        ("tick", "step_slot", 9),
    }
    assert not report["unresolved"]


@pytest.mark.parametrize(
    "body",
    [
        "read_slot(0); step_slot(1);",
        "if (ch) read_slot(0); else step_slot(0);",
        "read_slot(ch); slots[ch] = 0; step_slot(ch);",
        "read_slot(ch); ch++; step_slot(ch);",
    ],
)
def test_disconnected(tmp_path, body):
    """Require a shared lane and a feasible ordering with no intervening store."""
    report = scan(tmp_path, SIBLINGS + f"void tick(byte ch) {{ {body} }}\n")
    assert not report["machines"]
    assert any(u["function"] == "read_slot" for u in report["unresolved"])


def test_shadow(tmp_path):
    """Two static declarations with identical spelling are distinct positions."""
    report = scan(
        tmp_path,
        "static void read_pos(void) { static byte pos; use(data[pos]); }\n"
        "void tick(void) { read_pos(); pos++; }\n",
    )
    assert not report["machines"]
    assert report["unresolved"][0]["function"] == "read_pos"


def test_unknown_effect(tmp_path):
    """An unbound write from a nested call remains a barrier in its callers."""
    report = scan(
        tmp_path,
        SIBLINGS + """
static void clear(byte lane){slots[lane]=0;}
static void nested(byte ch){clear(ch+1);}
static void forward(byte ch){nested(ch);}
void tick(byte ch){read_slot(ch);forward(ch);step_slot(ch);}
""",
    )
    assert not report["machines"]


def test_entry_reset(tmp_path):
    """A traversal initialized before the call has no incoming cursor state."""
    result = scan(
        tmp_path,
        SIBLINGS + """
void tick(byte ch){slots[ch]=0; read_slot(ch); step_slot(ch);}
""",
    )
    assert not result["machines"]


def test_wrappers(tmp_path):
    """Record the complete binding path across a return and a declaration."""
    result = scan(
        tmp_path,
        """
static byte read(byte ch){return data[slots[ch]];}
static byte wrap(byte ch){return read(ch);}
void tick(byte ch){byte value=wrap(ch); use(value); slots[ch]++;}
""",
    )
    row = result["machines"][0]
    event = next(e for e in row["transitions"] if e["kind"] == "consume")
    assert [c["callee"] for c in event["calls"]] == ["wrap", "read"]


def test_distinct_position(tmp_path):
    """Resolving one offset must leave other inputs to the same access unresolved."""
    result = scan(
        tmp_path,
        """
static void read(void){use(data[pos+slots[0]]);}
void tick(void){read();pos++;}
""",
    )
    assert [u["cell"] for u in result["unresolved"]] == ["slots[0]"]


def test_unmatched_slots(tmp_path):
    """Separate disjoint constant slots from absent and disconnected advances."""
    result = scan(
        tmp_path,
        """
static void read(void){use(data[pos+slots[0]+slots[1]]);}
void step(void){slots[0]++;}
void tick(void){read();}
""",
    )
    assert {row["cell"]: row["cross"] for row in result["unresolved"]} == {
        "pos": "no-base-advance",
        "slots[0]": "no-ordered-binding",
        "slots[1]": "other-constant-slot",
    }
