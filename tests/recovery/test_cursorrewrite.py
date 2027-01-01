# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Source reductions on typed, inventory-backed C cursor sites."""

import subprocess

import pytest
from c_clearly.census import Unit
from sidlifter.recovery.cursorrewrite import rewrite

PLAYER = """typedef unsigned char byte;
static byte pos[8], data[256], sink;
void play(void) {
"""


def source(tmp_path, body):
    """Build a player with a byte table and mutable position."""
    path = tmp_path / "walk.c"
    path.write_text(PLAYER + body + "\n}\n")
    return path


def test_snapshot(tmp_path):
    """Post-increment returns the original stream offset."""
    path = source(
        tmp_path,
        """  byte i = pos[0];
  pos[0] = i + 1;
  sink = data[i];""",
    )
    result = rewrite(Unit(path))
    assert b"byte i = pos[0]++;\n  sink = data[i];" in result


def loop(tmp_path, terminal, extra="", after=""):
    """Reparse each candidate as C."""
    path = source(
        tmp_path,
        f"""  byte i = 3;
  for (;;) {{
    sink = data[i];
    {extra}
    if (i == 0) {{
      {terminal}
    }}
    i = i - 1;
  }}
  {after}""",
    )
    result = rewrite(Unit(path))
    path.write_bytes(result)
    Unit(path)
    return result


def test_loop(tmp_path):
    """Both explicit breaks and returning tails have a dead counter."""
    assert b"for (byte i = 3; i != 0xFF; --i)" in loop(tmp_path, "break;")
    tail = loop(tmp_path, "sink = 4; return;")
    assert b"}\n  sink = 4;\n" in tail and b"return" not in tail


@pytest.mark.parametrize(
    "terminal,extra,after",
    [
        ("break;", "", "sink = i;"),
        ("break;", "if (sink) continue;", ""),
        ("return;", "if (sink) break;", ""),
        ("sink = i; return;", "", ""),
        ("break;", "/* keep */", ""),
    ],
)
def test_no_fold(tmp_path, terminal, extra, after):
    """Control transfers, live counters and comments inhibit loop folding."""
    assert b"for (;;)" in loop(tmp_path, terminal, extra, after)


def test_stride(tmp_path):
    """Stride and original comment survive."""
    path = source(
        tmp_path,
        """  byte i = pos[0];
  pos[0] = i + 2;
  sink = data[i];
  byte j = pos[1];
  pos[1] = j /* saved */ + 1;
  sink = data[j];""",
    )
    assert rewrite(Unit(path)) == path.read_bytes()


@pytest.mark.parametrize("op", ["+", "-"])
def test_wrapping_exit(tmp_path, op):
    """Every entry byte visits the same number of elements, including zero."""
    path = source(
        tmp_path,
        f"""  byte i = pos[0];
  for (;;) {{
    sink += data[i];
    if (i == 0) {{
      return;
    }}
    i = i {op} 1;
  }}""",
    )
    result = rewrite(Unit(path))
    assert b"do {" in result and b"return;" not in result
    exe = tmp_path / "walk"
    driver = f"""
int main(void) {{
    for (unsigned n=0;n<256;n++) data[n]=1;
    for (unsigned n=0;n<256;n++) {{
        sink=0;
        pos[0]=n;
        play();
        if (sink!=(byte)(1 - ({op}1)*n)) return 1;
    }}
}}
"""
    program = result.decode() + driver
    subprocess.run(
        ["cc", "-std=c11", "-x", "c", "-", "-o", str(exe)],
        input=program,
        text=True,
        check=True,
    )
    subprocess.run([str(exe)], check=True)


def test_sentinel_start(tmp_path):
    """The first trip must run even when the iterator starts at the exit sentinel."""
    path = source(
        tmp_path,
        """  byte i = 255;
  for (;;) {
    sink = data[i];
    if (i == 0) { break; }
    i = i - 1;
  }""",
    )
    result = rewrite(Unit(path))
    assert b"do {" in result and b"while (i != 0xFF);" in result
