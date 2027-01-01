# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Corpus machine evidence on typed, named and indirect C streams."""

import pytest

from c_clearly.census import Unit
from sidlifter.recovery.machines import analyze


def scan(tmp_path, body):
    """Analyse a repeated entry point with independent channel and stream state."""
    path = tmp_path / "reader.c"
    path.write_text("""
typedef unsigned char byte;
static byte pos,osc,output[256];
static const byte data[256];
void use(byte);
void tick(byte ch) {
""" + body + "\n}")
    return analyze(Unit(path))


def test_terminal(tmp_path):
    """A disabled value has a gate on the next invocation."""
    result = scan(
        tmp_path,
        """
if(pos==255)return;
byte x=data[pos];
if(x==8)pos=255;
else if(x==9)pos=data[pos];
else if(x==10)pos=0;
else if(x!=11)pos++;""",
    )
    row = next(
        m
        for m in result["machines"]
        if any(e["kind"] == "advance" for e in m["transitions"])
    )
    assert row["complete"]
    assert {e["kind"] for e in row["transitions"]} == {
        "branch",
        "consume",
        "hold",
        "advance",
        "terminate",
        "restart",
        "redirect",
    }
    assert result["conditions"] == result["total_conditions"] == 5


def test_retry(tmp_path):
    """A back edge distinguishes an immediate retry from a later restart."""
    result = scan(tmp_path, "while(data[pos]==17)pos=0; pos+=2;")
    assert len(result["machines"]) == 1
    row = result["machines"][0]
    reset = next(e for e in row["transitions"] if e["kind"] == "restart")
    assert reset["retry"] and reset["value"] == 0


@pytest.mark.parametrize(
    "body,kind,order",
    [
        ("pos+=2;use(data[pos]);", "consume", "before"),
        ("byte i=ch+pos;output[i]=ch;pos=1+pos;", "emit", "after"),
        ("byte i=pos+2;use(data[pos]);pos=i;", "consume", "after"),
        ("pos=data[pos];", "consume", "after"),
    ],
)
def test_steps(tmp_path, body, kind, order):
    """Read, write, indirect and preincrement forms."""
    result = scan(tmp_path, body)
    assert len(result["machines"]) == 1
    row = result["machines"][0]
    first = row["transitions"][0]
    assert first["kind"] == kind and first["order"] == order
    assert row["transitions"][-1]["kind"] == (
        "redirect" if body.startswith("pos=data") else "advance"
    )


def test_incomplete(tmp_path):
    """A data-dependent stride leaves an explicit gap."""
    result = scan(tmp_path, "use(data[pos]); if(ch)pos++; else pos+=ch;")
    assert len(result["machines"]) == 1
    row = result["machines"][0]
    assert not row["complete"]
    assert "unknown" in {e["kind"] for e in row["transitions"]}


@pytest.mark.parametrize(
    "body,reason",
    [
        ("osc+=ch;pos++;", None),
        ("use(data[pos]);osc++;", "no-local-write"),
        ("pos=ch;use(data[pos]);pos++;", "overwritten-before-load"),
        ("use(data[pos]);pos+=ch;", "unclassified-update"),
        ("use(data[pos]);pos++;pos=0;", "disconnected-advance"),
    ],
)
def test_unresolved(tmp_path, body, reason):
    """Counters without consumption and disconnected updates remain outside coverage."""
    result = scan(tmp_path, body)
    assert not result["machines"]
    assert [r["reason"] for r in result["unresolved"]] == ([reason] if reason else [])


def test_record(tmp_path):
    """Combine two native width alternatives into one machine."""
    path = tmp_path / "native.c"
    path.write_text("""static unsigned short pc; static unsigned char data[65536];
void tick(void){unsigned char tag=data[pc];pc+=tag?1:3;}""")
    result = analyze(Unit(path))
    assert len(result["machines"]) == 1
    row = result["machines"][0]
    assert [e["stride"] for e in row["transitions"] if e["kind"] == "advance"] == [1, 3]
    assert not result["unresolved"]


def test_unrelated_table(tmp_path):
    """Copying an unrelated table entry cannot establish a redirect."""
    result = scan(tmp_path, "use(data[pos]);pos=data[ch];")
    assert not result["machines"]


def test_split_pair(tmp_path):
    """Two packed reads after the same advance form one candidate."""
    result = scan(
        tmp_path,
        """
byte old=pos;
pos=old+2;
osc=osc+(old>253);
use(data[((unsigned short)osc<<8)|pos]);
use(data[1+(((unsigned short)osc<<8)|pos)]);
""",
    )
    assert len(result["machines"]) == 1
    row = result["machines"][0]
    assert row["high"] == "osc" and len(row["accesses"]) == 2
    assert not result["unresolved"]
