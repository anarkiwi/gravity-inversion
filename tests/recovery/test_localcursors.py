# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Loop induction evidence for indexed data, helper calls and per-lane state."""

import pytest

from c_clearly.census import Unit
from sidlifter.recovery.localcursors import detect


def scan(tmp_path, text):
    """Parse standalone player loops with no generated identifiers."""
    path = tmp_path / "iterations.c"
    path.write_text(
        "typedef unsigned char byte;\n"
        "static byte position[8], limit[8], data[256], sink[256];\n" + text,
        encoding="utf-8",
    )
    return detect(Unit(path))


def test_channels(tmp_path):
    """A descending outer traversal contains an independent wrapping inner cursor."""
    outer, inner = scan(
        tmp_path,
        """void run(void) {
    for(byte ch=2; ch!=255; --ch) {
        byte p=position[ch];
        position[ch]=p+1;
        if ((byte)(p+1)>=limit[ch]) position[ch]=0;
        byte i=position[ch]+2;
        sink[ch]=data[i];
    }
}
""",
    )
    assert (outer["kind"], outer["cell"], outer["stride"], outer["line"]) == (
        "local",
        "ch",
        -1,
        4,
    )
    assert (
        inner["function"],
        inner["kind"],
        inner["cell"],
        inner["stride"],
        inner["line"],
    ) == (
        "run",
        "lane",
        "position[ch]",
        1,
        6,
    )
    assert inner["evidence"] == {
        "guard_lines": [7],
        "access_lines": [9],
        "reset_lines": [7],
    }


def test_labels_and_calls(tmp_path):
    """A helper uses the first parameter as a subscript, the other is an operand."""
    rows = scan(
        tmp_path,
        """static void send(byte channel, byte value) {sink[channel]=value;}
void run(void) {
    byte lane=6, volume=0;
again:
    send(lane,volume);
    if(!lane) return;
    ++volume;
    lane-=2;
    goto again;
}
""",
    )
    (index,) = rows
    assert (index["cell"], index["stride"], index["evidence"]) == (
        "lane",
        -2,
        {"access_lines": [7], "guard_lines": [8]},
    )


def test_synchronized_and_reused(tmp_path):
    """Disambiguate different back edges for one declaration and paired updates."""
    rows = scan(
        tmp_path,
        """void run(byte start) {
    byte i=0;
    for (; i<8; i+=2,start++) sink[i]=data[start];
    for (i=7; i>0; i--) sink[i]=0;
}
""",
    )
    assert [(r["cell"], r["stride"], r["line"]) for r in rows] == [
        ("i", 2, 5),
        ("start", 1, 5),
        ("i", -1, 6),
    ]


@pytest.mark.parametrize(
    "body",
    [
        "for(byte i=4;i;i--) v >>= 1;",
        "for(byte i=0;i<4;i++) v+=sizeof(data[i]);",
        "for(byte i=0;i<4;i++) sink[sizeof(i)]=v;",
        "for(byte i=0;i<4;i++) {byte i=1; sink[i]=v;}",
        "for(byte i=0;i<4;i++) {i=v; sink[i]=0;}",
        "for(byte i=0;i<4;i++) {if(v) {sink[i]=0; return;}}",
        "for(byte i=0;i<4;i=v+1) sink[i]=0;",
        "for(byte i=1;i<8;i*=2) sink[i]=0;",
        "for(byte i=0;i<4;i++) discard(i);",
    ],
)
def test_no_induction(tmp_path, body):
    """Exclude counters, unrelated declarations and loads off the recurrent path."""
    assert not scan(
        tmp_path,
        "static void discard(byte i) {i=1; sink[i]=1;}\n"
        "void run(byte v) {" + body + "}",
    )


@pytest.mark.parametrize(
    "body",
    [
        "position[i]++; sink[i]=data[position[i+1]];",
        "position[i]++; position[i]=0; sink[i]=data[position[i]];",
        "position[i]++; sink[i]=limit[i];",
    ],
)
def test_distinct_position(tmp_path, body):
    """Reject reads from another lane and observations after a killing store."""
    (outer,) = scan(tmp_path, "void run(void){ for(byte i=0; i<3; ++i){" + body + "}}")
    assert outer["kind"] == "local" and outer["cell"] == "i"
