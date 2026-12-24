# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Evidence of a word advance must match a packed address and the same byte carry."""

import pytest

from wayward_eagle.census import Unit
from recovery.wordcursors import detect

HEADER = """
typedef unsigned char byte;
typedef unsigned short word;
static byte p[6], data[65536], sink;
__attribute__((noreturn)) void bad(void);
"""


def scan(tmp_path, body):
    """Scan C lifted into separate byte lanes."""
    path = tmp_path / "steps.c"
    path.write_text(HEADER + body)
    return detect(Unit(path))


def test_saved_carry(tmp_path):
    """Saved carry reaches an assigned temporary, operand order is immaterial."""
    (row,) = scan(
        tmp_path,
        """
void play(void) {
    word base = (word)p[5]<<8 | p[2];
    sink = data[base];
    sink = data[base + 2];
    byte carry = p[2] > 252;
    p[2] = 3 + p[2];
    byte next = p[5] + carry;
    p[5] = next;
}
""",
    )
    assert (row["cell"], row["high"], row["stride"]) == ("p[2]", "p[5]", 3)
    assert row["evidence"]["reads"] == [9, 10]
    assert row["evidence"]["stores"] == [12, 14]


@pytest.mark.parametrize(
    "condition,high,called,match",
    [
        ("== 255", 1, True, True),
        ("> 254", 1, True, True),
        ("== 254", 1, True, False),
        ("!= 255", 1, True, False),
        ("== 255", 2, True, False),
        ("== 255", 1, False, False),
    ],
)
def test_remote(tmp_path, condition, high, called, match):
    """The reader invokes a helper that conditionally increments the matching upper byte."""
    found = scan(
        tmp_path,
        f"""
static void step(void) {{
    byte old = p[0];
    p[0] = old + 1;
    if (old {condition}) p[{high}]++;
}}
void play(void) {{
    {"step();" if called else ""}
    sink=data[p[0] | ((word)p[1] << 8)];
}}
""",
    )
    if match:
        (row,) = found
        assert row["function"] == "step" and row["line"] == 9
        assert row["evidence"]["calls"] == [13] and row["evidence"]["reads"] == [14]
    else:
        assert not found


@pytest.mark.parametrize(
    "between", ["p[0]=42;", "sink++; p[1]=0;", "if (sink) p[0]++;", "other();"]
)
def test_interference(tmp_path, between):
    """A write or opaque call between the snapshot and low store invalidates the carry."""
    assert not scan(
        tmp_path,
        f"""
void other(void);
void play(void) {{
    sink=data[p[0] | ((word)p[1] << 8)];
    byte carry=p[0]>252;
    {between}
    p[0]=p[0]+3;
    p[1]=p[1]+carry;
}}
""",
    )


@pytest.mark.parametrize(
    "body,kind,stride",
    [
        (
            """
void play(void) {
    byte old=p[1];
    p[1]=old+10;
    if(old>=246) bad();
    sink=data[p[1] | ((word)p[2] << 8)];
}
""",
            "overflow-trap",
            10,
        ),
        (
            """
static byte low,high;
void play(void){
    sink=data[low | ((word)high << 8)];
    byte old=low;
    low=old+4;
    high=high+(old>251);
}
""",
            "record",
            4,
        ),
    ],
)
def test_word_evidence(tmp_path, body, kind, stride):
    """Each packed record has one witness, including a step guarded by a trap."""
    (row,) = scan(tmp_path, body)
    assert row["evidence"]["kind"] == kind
    assert row["stride"] == stride
