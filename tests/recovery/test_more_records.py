# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Word positions, projected updates and advancing before consumption."""

import pytest

from c_clearly.census import Unit
from sidlifter.recovery.records import records


def analyze(tmp_path, body):
    """Recover records for an isolated reader."""
    file = tmp_path / "reader.c"
    file.write_text("""
typedef unsigned char byte;
typedef unsigned short word;
static byte lo[3], hi[3], data[65536];
static word pos;
void consume(byte);
void reader(byte lane) {
""" + body + "\n}\n")
    return list(records(Unit(file)))


@pytest.mark.parametrize("width,carry", [(1, "==255"), (2, ">253")])
def test_before_read(tmp_path, width, carry):
    """An old low byte can determine carry before the record is read."""
    source = f"""
    byte old=lo[lane];
    lo[lane]=old+{width};
    hi[lane]=hi[lane]+(old{carry});
    consume(data[1+(((word)hi[lane]<<8)|lo[lane])]);
    """
    (row,) = analyze(tmp_path, source)
    assert row["cases"][0]["stride"] == width
    assert row["lookup"] > max(row["advance"])
    assert row["before"] and len(row["advance_vertices"]) == 2
    assert not analyze(tmp_path, source.replace(carry, ">250"))


def test_projected(tmp_path):
    """Both projections must name the same word update."""
    source = """
    word p=lo[lane]|((word)hi[lane]<<8);
    consume(data[p]);
    lo[lane]=p+3;
    hi[lane]=(word)(p+3)>>8;
    """
    (row,) = analyze(tmp_path, source)
    assert row["cases"][0]["stride"] == 3
    assert not analyze(tmp_path, source.replace("(p+3)", "(p+4)"))


@pytest.mark.parametrize("update", ["pos += width;", "pos = width + pos;"])
def test_native(tmp_path, update):
    """A persistent word can advance by the record's selected length."""
    source = "byte width=data[pos]?2:4;\n" + update
    (row,) = analyze(tmp_path, source)
    assert row["low"] == "pos" and row["high"] is None
    assert not row["before"] and len(row["advance_vertices"]) == 1
    assert [case["stride"] for case in row["cases"]] == [2, 4]
    assert not analyze(tmp_path, source + "pos=0;")
