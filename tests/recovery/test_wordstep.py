# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Word step rendering and safety gates."""

import subprocess

import pytest

from wayward_eagle.census import Unit
from recovery.inventory import inventory
from recovery.wordstep import edits

_SOURCE = """
typedef unsigned char byte;
typedef unsigned short word;
static byte p[4], data[65536], sink;
void play(void) {
    sink = data[p[0] | ((word)p[1]<<8)];
    byte carry = p[0] > 252;
    p[0] = p[0] + 3;
    p[1] = p[1] + carry;
}
"""


def render(tmp_path, source):
    """Reparse the resulting C and return its source."""
    path = tmp_path / "step.c"
    path.write_text(source)
    unit = Unit(path)
    result = unit.c.text
    for start, end, replacement in sorted(edits(unit, inventory(unit)), reverse=True):
        result = result[:start] + replacement + result[end:]
    path.write_bytes(result)
    Unit(path)
    return result.decode()


def test_saved(tmp_path):
    """Both stores and a live high result agree over the full 16-bit domain."""
    source = _SOURCE.replace(
        "p[1] = p[1] + carry;",
        """byte top = p[1] + carry;
    p[1] = top;
    sink = top;
    sink ^= data[p[2] | ((word)p[3]<<8)];
    byte overflow = p[2] >= 255;
    p[2] = p[2] + 1;
    p[3] = p[3] + overflow;""",
    )
    out = render(tmp_path, source)
    assert "byte top = cursor_advance(&p[0], 3);" in out
    assert "cursor_advance(&p[2], 1);" in out
    assert out.count("static inline") == 1
    exe = tmp_path / "test"
    subprocess.run(
        ["cc", "-std=c11", "-x", "c", "-", "-o", str(exe)],
        input=out + """
int main(void) {
    for (unsigned i=0;i<65536;++i) {
        p[0]=p[2]=i;
        p[1]=p[3]=i>>8;
        play();
        if ((p[0] | p[1]<<8) != (word)(i+3) || sink != p[1] ||
            (p[2] | p[3]<<8) != (word)(i+1)) return 1;
    }
}
""",
        text=True,
        check=True,
    )
    subprocess.run([str(exe)], check=True)


def test_conditional(tmp_path):
    """Upper byte access stays inside the branch, including an observer of the old byte."""
    source = _SOURCE.split("    byte carry", maxsplit=1)[0] + """    byte old = p[0];
    p[0] = old + 1;
    if (old == 255) {
        byte top = p[1];
        p[1] = top + 1;
        sink = top;
    }
}
"""
    assert "++p[0];\n    if (p[0] == 0) {\n        byte top = p[1];" in render(
        tmp_path, source
    )
    live = source.replace("sink = top;", "sink = old;")
    assert render(tmp_path, live) == live


@pytest.mark.parametrize(
    "before,after",
    [
        ("static byte p", "static volatile byte p"),
        ("p[1]", "p[3]"),
        ("+ carry;", "+ carry; sink = carry;"),
        ("byte carry", "volatile byte carry"),
        ("byte carry", "unsigned carry"),
        ("p[0] + 3", "p[0] + /* step */ 3"),
        ("void play", "int cursor_advance; void play"),
        ("p[1] = p[1]", "sink++; p[1] = p[1]"),
        ("p[1] = p[1] + carry;", "p[1] = carry + p[1];"),
    ],
)
def test_skip(tmp_path, before, after):
    """Only fold adjacent plain bytes, dead carry, and complete statements."""
    source = _SOURCE.replace(before, after)
    assert render(tmp_path, source) == source


def test_mixed_inventory(tmp_path):
    """A forwarded cursor has list evidence, independent of word step evidence."""
    path = tmp_path / "mixed.c"
    path.write_text(_SOURCE)
    unit = Unit(path)
    rows = [{"kind": "forwarded", "evidence": []}, *inventory(unit)]
    assert any(
        b"cursor_advance(&p[0], 3)" in replacement
        for _, _, replacement in edits(unit, rows)
    )
