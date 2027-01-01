# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Split record positions and nested cursor evidence from parsed C."""

import pytest
from c_clearly.census import Unit
from sidlifter.recovery import records as record_pass

READER = """
typedef unsigned char byte;
static byte lo[8], hi[8], phase[8];
static const byte data[65536];
void consume(byte);

void child(byte lane){
    consume(data[phase[lane]]);
    phase[lane]++;
}

static byte width(byte slot){
    if(data[slot]&64) return 1;
    phase[slot]=0;
    return 2;
}

void tick(byte ch){
    byte l=lo[ch];
    byte h=hi[ch];
    unsigned short word=((unsigned short)h<<8)|l;
    byte tag=data[word];
    byte extra=tag?width(ch):0;
    l=extra+3+l;
    lo[ch]=l;
    hi[ch]=h+(l<extra+3);
}
"""


def records(tmp_path, source):
    """Return only the record candidates for a single translation unit."""
    path = tmp_path / "reader.c"
    path.write_text(source)
    return list(record_pass.records(Unit(path)))


def test_nested_cursor(tmp_path):
    """Only the longest record resets the child, despite distinct parameter names."""
    (row,) = records(tmp_path, READER)
    assert (row["function"], row["low"], row["high"]) == ("tick", "lo[ch]", "hi[ch]")
    assert sorted(
        (
            case["stride"],
            [(child["function"], child["cell"]) for child in case["children"]],
        )
        for case in row["cases"]
    ) == [(3, []), (4, []), (5, [("child", "phase[lane]")])]


@pytest.mark.parametrize(
    "original,replacement",
    [
        ("l<extra+3", "l<extra+2"),
        ("hi[ch]=", "hi[0]="),
        ("data[word]", "data[ch]"),
        ("return 2;", "return slot;"),
        ("h<<8", "h<<7"),
    ],
)
def test_incomplete_record(tmp_path, original, replacement):
    """Require a matching pack, lookup, bounded width and carry into the same position."""
    assert not records(tmp_path, READER.replace(original, replacement))


def test_guard_and_binding(tmp_path):
    """A different lane argument rules out the nested link."""
    (row,) = records(tmp_path, READER.replace("width(ch)", "width(0)"))
    short, medium, long = row["cases"]
    assert short["guards"] == [{"test": "tag", "taken": False}]
    assert medium["guards"][-1]["taken"]
    assert not long["guards"][-1]["taken"]
    assert not long["children"]
