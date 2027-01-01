"""Tests for sidlifter/readability.py: the generated C the readability census ratchets."""

import subprocess
import tomllib

import pytest
from c_clearly.adapter import adapter

from sidlifter import (
    readability,
    reading,
)
from sidlifter.transliterate import write
from sidlifter.constructs import ROOT


def test_generate_writes_c_and_header(tmp_path):
    """A fuzz player's translation is written as <name>.c including <name>.h."""
    path = readability.generate("fuzz-loop-0", tmp_path)
    assert path == tmp_path / "fuzz-loop-0.c"
    assert '#include "fuzz-loop-0.h"' in path.read_text(encoding="utf-8")
    assert (tmp_path / "fuzz-loop-0.h").is_file()
    assert (tmp_path / "reading" / path.name).is_file()


@pytest.mark.parametrize(
    "name, view", [("readability", "typed"), ("bytewise", "bytes")]
)
def test_ratchet_config_counts_the_generated_c(tmp_path, name, view):
    """Each view's adapter options give each generated file's classes and complexity."""
    targets = ["fuzz-loop-0", "fuzz-jsr3-0"]
    readability.main([*targets, "--out", str(tmp_path), "-j", "2", "--no-reading"])
    assert not (tmp_path / "reading").exists()
    cfg = tomllib.loads((ROOT / "virtuous-cycles.toml").read_text(encoding="utf-8"))
    metric = next(m for m in cfg["metric"] if m["name"] == name)
    assert metric["adapter"] == "c-clearly-census"
    assert metric["options"]["files"] == [f"out/readability/{view}/*.c"]
    options = dict(metric["options"], files=[str(tmp_path / view / "*.c")])
    options["include"] = [str(tmp_path / view), str(ROOT / "sidlifter" / "c64")]
    got = adapter(options)
    assert got["fuzz-loop-0:goto"] == 0
    assert got["fuzz-jsr3-0:cognitive-complexity"] > 0
    assert got["fuzz-loop-0:size"] > 0
    assert not any(k.endswith((":lines", ":statements")) for k in got)


def test_report_rows_pick_the_targets_and_their_verdict():
    """A report's rows of the named targets, and whether any of them is worse."""
    text = "\n".join(
        [
            "readability  emomyst:size                   88     89      ok",
            "readability  emomyst:copy-variable          35     9       worse",
            "readability  ghouls:size                    150    140     worse",
            "metrics: done",
        ]
    )
    rows, worse = readability.report_rows(text, {"emomyst"})
    assert len(rows) == 2 and worse
    rows, worse = readability.report_rows(text, {"commando"})
    assert not rows and not worse
    _, worse = readability.report_rows(text.replace("worse", "better"), {"ghouls"})
    assert not worse


def test_reading_split(tmp_path):
    """Reading copies resolve sibling offsets without changing the compiler input."""

    play = """typedef unsigned char byte;
void io_write(unsigned short,byte);
extern const byte offsets[];
byte x;
void cgen_play(byte i){io_write(0xd402+offsets[i],x);}
"""
    units = {"a_play.c": play, "a_state.c": "const byte offsets[]={0,7,14};"}
    paths = write(tmp_path, units, "", "a.h")
    assert paths == [tmp_path / name for name in units]
    assert paths[0].read_text(encoding="utf8") == play
    text = (tmp_path / "reading/a_play.c").read_text(encoding="utf8")
    assert "pulse_low_register_input" in text and "{0,7,14}" not in text


def test_guard_costs(tmp_path, monkeypatch):
    """Simplify dead control and reject a rewrite that adds a branch."""

    path = tmp_path / "play.c"
    head = "void trap(int); void cgen_play(int q)"
    body = "{ if (q) { if (0) { trap(1); } } }"
    path.write_text(head + body, encoding="utf8")
    view = reading.emit(path)
    assert "trap(1)" not in view.read_text(encoding="utf8")
    path.write_text(head + "{}", encoding="utf8")
    monkeypatch.setattr(reading.regions, "rewrite", lambda _: (head + body).encode())
    assert reading.emit(path).read_bytes() == path.read_bytes()


def test_reading_branch(tmp_path):
    """Private aliases preserve preprocessed tokens and the original translation."""
    path = tmp_path / "player.c"
    source = """#include <stdint.h>
void io_write(uint16_t, uint8_t);
uint8_t S_A, S_B;
void update(uint8_t i) {
    uint8_t x=S_A;
    if(i) x=S_B;
    io_write(0xd404,x);
}
"""
    path.write_text(source, encoding="utf8")
    view = reading.emit(path)
    assert path.read_text(encoding="utf8") == source
    assert "stored_control" in view.read_text(encoding="utf8")
    assert preprocess(path) == preprocess(view)


def preprocess(path):
    """Compare expanded tokens independently of formatting."""
    return subprocess.check_output(["gcc", "-E", "-P", path]).split()
