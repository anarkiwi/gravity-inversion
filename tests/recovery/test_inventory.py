# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Cross-function cursor inventory over independently constructed C examples."""

import pytest

from wayward_eagle.census import Unit
from recovery.inventory import inventory


def source(tmp_path, body):
    """Two distinct arrays with the same element type."""
    path = tmp_path / "walk.c"
    path.write_text("""typedef unsigned char byte;
static byte pos[8], data[256], scratch, sink;
""" + body)
    return path


def test_saved_index(tmp_path):
    """Both the previous offset and the next offset can index a stream."""
    path = source(
        tmp_path,
        """
void tick(void) {
    byte previous = pos[0];
    pos[0] = previous + 1;
    sink = data[previous];
    byte order = pos[1];
    pos[1] = order + 2;
    sink = data[order + 2];
}
""",
    )
    rows = inventory(Unit(path), "tick")
    assert [
        (r["cell"], r["stride"], r["kind"], r["evidence"]["reads"]) for r in rows
    ] == [
        ("pos[0]", 1, "snapshot", [7]),
        ("pos[1]", 2, "snapshot", [10]),
    ]


def test_merged_widths(tmp_path):
    """Keep distinct advancing paths through a saved offset and direct calls."""
    rows = inventory(
        Unit(
            source(
                tmp_path,
                """
void store(byte lane, byte next) { pos[lane] = next; }
void send(byte lane, byte value) { store(lane, value + 1); }
void play(byte voice) {
    byte i = pos[voice];
    sink = data[i];
    if(sink) i = i+1;
    scratch=i;
    send(voice,scratch);
}
""",
            )
        )
    )
    (row,) = rows
    assert row["kind"] == "forwarded"
    assert (row["cell"], row["stride"]) == ("pos[lane]", [1, 2])
    assert row["evidence"][0]["functions"] == ("store", "send", "play")


def test_returned(tmp_path):
    """Match the selected return through a temporary to its destination lane."""
    rows = inventory(
        Unit(
            source(
                tmp_path,
                """
byte read(byte i) {
    byte at = pos[i];
    sink = data[at];
    if (sink==255) return 0;
    return (byte)(at + 3);
}
void play(byte voice) {
    byte next = sink ? read(voice) : 0;
    pos[voice] = next;
}
""",
            )
        )
    )
    (row,) = rows
    assert (row["function"], row["cell"], row["stride"]) == ("play", "pos[voice]", 3)
    assert row["evidence"][0]["reads"] == [6]


@pytest.mark.parametrize(
    "body",
    [
        "byte i=pos[0]; pos[0]=i+1; pos[0]=0; sink=data[i];",
        "byte i=pos[0]; sink=data[i]; store(1,i+1);",
        "byte i=pos[0]; sink=data[i]; store(0,i);",
        "byte i=pos[0]; sink=data[i]; store(0,i+sink);",
        "byte i=pos[0]; sink=data[i]; pos[0]=0; store(0,i+1);",
        "pos[0]=read(1);",
        "byte next=read(0); pos[0]=0; pos[0]=next;",
        "byte i=pos[0]; store(0,i+1);",
        "byte i=pos[0]; sink=data[i]; if(sink) scratch=i; store(0,scratch+1);",
    ],
)
def test_reject(tmp_path, body):
    """Unrelated reads, disconnected updates and clobbers are insufficient."""
    rows = inventory(
        Unit(
            source(
                tmp_path,
                """
void store(byte lane, byte next) { pos[lane]=next; }
byte read(byte lane) { sink=data[pos[lane]]; return pos[lane]+1; }
void play(void) { """ + body + " }",
            )
        )
    )
    assert not rows


def test_single_word_witness(tmp_path):
    """A trapped carry belongs to the word, with no duplicate low-byte result."""
    rows = inventory(
        Unit(
            source(
                tmp_path,
                """
extern void stop(void) __attribute__((noreturn));
void play(void) {
    sink=data[pos[0] | ((unsigned short)pos[1]<<8)];
    byte old=pos[0];
    pos[0]=old+4;
    if(old>=252)stop();
}
""",
            )
        )
    )
    (row,) = rows
    assert (row["kind"], row["high"], row["stride"]) == ("word", "pos[1]", 4)
