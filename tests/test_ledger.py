"""Tests for tools/ledger.py on a synthetic PSID with a byte of each class: code the song runs,
code only forcing runs, code only a patched run runs, a jump table, song data, state and an
unread table."""

import json

import numpy as np
import pytest
from jennings.acme import assemble

import fuzzplayer
import ledger

PLAYER = """
init:
    rts
jumps !byte <t0, <t1
unused !byte 9, 9, 9
play:
    ldy cmd
    lda jumps,y
    sta guard+1
guard jsr t0
    ldx pos
    lda song,x
    bpl +
    lda #0
+   and #1
    sta cmd
    lda #5
    sta cell
    lda cell
    cmp #5
    beq +
forced inc extra
+   inc pos
    lda pos
    and #3
    sta pos
    rts
t0  inc c0
    rts
t1  inc c1
    rts
song !byte $80, $80, $80, $80
pos !byte 0
cmd !byte 0
cell !byte 0
c0 !byte 0
c1 !byte 0
extra !byte 0
"""

VOICE3 = """
init:
    rts
play:
    lda $d41c
    sta $d401
    rts
"""

NOPLAIN = """
init:
    rts
play:
    lda $d41b
    lda $d012
    rts
"""


@pytest.fixture(scope="module", name="tune")
def fixture_tune():
    """(PSID, symbols, report) of the synthetic player."""
    psid, syms = assemble(fuzzplayer.HEADER + PLAYER + "\n}\n")
    layout = {
        "code": [syms["play"], syms["song"]],
        "tables": [{"name": "unused", "address": syms["unused"], "length": 3}],
    }
    return psid, syms, ledger.report(psid, layout=layout)


def test_classes(tune):
    """Each byte is the class of the first run that shows it: the forced instruction, the
    patched target's code, both jump table entries, the song bytes and the state."""
    _, syms, r = tune
    got = r["union"]
    assert r["states"] == [got] and "uncertified" not in r
    assert got["forced"] == 3 and got["patched"] == 4
    assert got["target"] == 2 and got["song"] == 4
    assert got["state"] == 5
    assert sum(got.values()) == syms["extra"] + 1 - syms["init"]


def test_untouched(tune):
    """Init's code, the unread table and the cell only a forced run stores are never
    touched, each one run; inside the layout only the unread table is."""
    _, syms, r = tune
    lo, at = syms["unused"], syms["extra"]
    assert r["untouched"] == [[syms["init"], syms["init"]], [lo, lo + 2], [at, at]]
    assert r["layout"] == {"unused": [[lo, lo + 2]]}


def test_runs_and_counts():
    """Maximal runs of a mask, and the counts of a class array, outside bytes left out."""
    mask = np.zeros(0x10000, bool)
    mask[[3, 4, 5, 9, 0xFFFF]] = True
    assert ledger.runs(mask).tolist() == [[3, 5], [9, 9], [0xFFFF, 0xFFFF]]
    classes = np.full(0x10000, ledger.OUTSIDE, np.uint8)
    classes[:3] = [0, 6, 6]
    assert ledger.counts(classes) == dict.fromkeys(ledger.CLASSES, 0) | {
        "certified": 1,
        "untouched": 2,
    }


def test_uncertified():
    """A tune reading voice 3 is accounted for from its plain run, and says why; one whose
    plain run also loads other I/O has no ledger, only the reason."""
    psid, _ = assemble(fuzzplayer.HEADER + VOICE3 + "\n}\n")
    r = ledger.report(psid)
    assert "voice 3" in r["uncertified"]
    assert r["union"]["certified"] == 7 and r["untouched"] == [[0x1000, 0x1000]]
    psid, _ = assemble(fuzzplayer.HEADER + NOPLAIN + "\n}\n")
    assert ledger.report(psid) == {
        "uncertified": "play's plain run: loads I/O at $D012"
    }


def test_cli(tune, tmp_path, capsys):
    """The command line prints each tune's table and runs, taking the layout beside the
    PSID, and writes the report as JSON."""
    psid, syms, r = tune
    path, out = tmp_path / "synthetic.sid", tmp_path / "l.json"
    path.write_bytes(psid)
    path.with_suffix(".json").write_text(
        json.dumps(
            {
                "code": [syms["play"], syms["song"]],
                "tables": [{"name": "unused", "address": syms["unused"], "length": 3}],
            }
        ),
        "utf-8",
    )
    assert ledger.main([str(path), "--json", str(out), "--jobs", "1"]) == 0
    assert json.loads(out.read_text("utf-8"))[str(path)] == r
    text = capsys.readouterr().out
    assert "synthetic: certified" in text and "untouched in unused" in text
    path.with_suffix(".json").write_text("{}", "utf-8")
    bare = tmp_path / "noplain.sid"
    bare.write_bytes(assemble(fuzzplayer.HEADER + NOPLAIN + "\n}\n")[0])
    assert ledger.main([str(path), str(bare), "--jobs", "1"]) == 0
    text = capsys.readouterr().out
    assert "untouched in" not in text and "noplain: play's plain run" in text
