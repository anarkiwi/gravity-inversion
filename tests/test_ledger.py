"""Tests for sidlifter/ledger.py on synthetic PSIDs with a byte of each class: code play's
certified runs run, a side the code never takes, a jump table, song data, state, init's code,
state and data, fill, unrun code and an unread table."""

import json

import numpy as np
import pytest
from jennings.acme import assemble

from sidlifter import (
    fuzzplayer,
    ledger,
    liftcheck,
)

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
    """Each byte is the class of the first run that shows it: play's certified code, the
    jump table entry and song bytes it reads, the state it stores and init's code; the side
    only an interrupt's write opens and the code only its other entry reaches are not
    certified."""
    _, syms, r = tune
    got = r["union"]
    assert "unproven" not in r and r["sides"] == {"closed": 1, "open": 1}
    assert got["song"] == 5 and got["state"] == 4 and got["init"] == 1
    assert got["certified"] == syms["song"] - syms["play"] - 4 - 3
    assert got["synthetic"] == got["entry"] == 0
    assert sum(got.values()) == syms["extra"] + 1 - syms["init"]


def test_untouched(tune):
    """The jump target no song selects and the side only an interrupt's write opens are unrun
    code; the other jump entry, the unread table and the cells only those two store are
    unexplained; inside the layout, those of its code range and the table."""
    _, syms, r = tune
    lo, forced, t1 = syms["unused"], syms["forced"], syms["t1"]
    unrun = [{"run": [forced, forced + 2]}, {"run": [t1, t1 + 3]}]
    assert not r["fill"] and r["candidates"] == unrun
    assert r["unexplained"] == [
        {"run": [syms["jumps"] + 1, lo + 2], "bytes": "40090909"},
        {"run": [syms["c1"], syms["extra"]], "bytes": "0000"},
    ]
    assert r["layout"] == {
        "untouched": {
            "code": [[forced, forced + 2], [t1, t1 + 3]],
            "unused": [[lo, lo + 2]],
        },
        "init": {},
        "play": {},
    }


def test_unreachable():
    """A side a constant in a register closes is unreachable, whatever interrupts write."""
    src = PLAYER.replace("    lda cell\n", "")
    r = ledger.report(assemble(fuzzplayer.HEADER + src + "\n}\n")[0])
    assert r["sides"] == {"closed": 1, "unreachable": 1}


def test_runs_and_counts():
    """Maximal runs of a mask, and the counts of a class array, outside bytes left out."""
    mask = np.zeros(0x10000, bool)
    mask[[3, 4, 5, 9, 0xFFFF]] = True
    assert ledger.runs(mask).tolist() == [[3, 5], [9, 9], [0xFFFF, 0xFFFF]]
    classes = np.full(0x10000, ledger.OUTSIDE, np.uint8)
    classes[:3] = [
        0,
        ledger.CLASSES.index("untouched"),
        ledger.CLASSES.index("untouched"),
    ]
    assert ledger.counts(classes) == dict.fromkeys(ledger.CLASSES, 0) | {
        "certified": 1,
        "untouched": 2,
    }


def test_unproven():
    """A play whose runs lean on a device it reads has no certified facts: the ledger says
    why and classes nothing."""
    r = ledger.report(assemble(fuzzplayer.HEADER + NOPLAIN + "\n}\n")[0])
    assert set(r) == {"unproven"}
    want = "entry $1001 loads a volatile address at $1004: $D012, no input"
    assert r["unproven"] == want


def test_voice3_is_proven():
    """A play that loads voice 3's envelope alone has facts for its every answer."""
    r = ledger.report(assemble(fuzzplayer.HEADER + VOICE3 + "\n}\n")[0])
    assert "unproven" not in r and not r["candidates"]


def test_cli(tune, tmp_path, capsys):
    """The command line prints each tune's table and runs, taking the layout beside the
    PSID, and writes the report as JSON; a tune without certified facts prints why."""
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
    assert ledger.main([str(path), "--json", str(out)]) == 0
    assert json.loads(out.read_text("utf-8"))[str(path)] == r
    text = capsys.readouterr().out
    assert "synthetic: certified" in text and "layout untouched in unused" in text
    assert "sides: 1 closed, 1 open" in text
    path.with_suffix(".json").write_text("{}", "utf-8")
    bare = tmp_path / "noplain.sid"
    bare.write_bytes(assemble(fuzzplayer.HEADER + NOPLAIN + "\n}\n")[0])
    assert ledger.main([str(path), str(bare)]) == 0
    text = capsys.readouterr().out
    assert "layout untouched" not in text
    assert f"noplain: {ledger.report(bare.read_bytes())['unproven']}" in text


INIT = """
init:
    inc iboth
    ldx #2
-   lda itab,x
    sta istate,x
    dex
    bpl -
    cpx #$80
b1  beq rare
    cpx #$81
    beq junk
    cpx #$82
    beq half
    cpx #$83
b4  beq lone
    jmp done
rare inc istate
done rts
play:
    ldx pos
    lda song,x
    sta $d400
    inx
    txa
    and #1
    sta pos
    rts
song !byte 1, 2
pos !byte 0
half !byte $ea
itab !byte 7, 8, 9
istate !byte 0, 0, 0
iboth !byte 0
pad !fill 10, $ff
lone inc istate
    rts
junk !byte $02, $12, $33
short !fill 4, $ff
end
"""


@pytest.fixture(scope="module", name="init_tune")
def fixture_init_tune():
    """(symbols, report) of a player whose init has its own code, data and state."""
    psid, syms = assemble(fuzzplayer.HEADER + INIT + "\n}\n")
    layout = {
        "code": [syms["init"], syms["end"]],
        "tables": [{"name": "itab", "address": syms["itab"], "length": 4}],
    }
    return syms, ledger.report(psid, layout=layout)


def test_init_classes(init_tune):
    """Init's run code, the bytes it stores (one also loaded) and the table only it loads
    take init's classes; a run of one value at least FILL long is fill."""
    syms, r = init_tune
    got = r["union"]
    assert got["init"] == syms["rare"] - syms["init"] + 1
    assert got["init_state"] == 4 and got["init_data"] == 3
    assert got["fill"] == 10 and r["fill"] == [[syms["pad"], syms["pad"] + 9, 0xFF]]
    assert got["song"] == 2 and got["state"] == 1
    assert got["untouched"] == 3 + 1 + 4 + 7


def test_candidates(init_tune):
    """Unrun code init's untaken branches enter is a candidate, as dejennings decodes it from
    the runs: up to an exit, into a byte init also loads, or through a JAM; the rest of the
    bytes it never decodes stay unexplained."""
    syms, r = init_tune
    rare, half, lone, junk = (syms[k] for k in ("rare", "half", "lone", "junk"))
    assert r["candidates"] == [
        {"run": [rare, rare + 2]},
        {"run": [half, half]},
        {"run": [lone, junk]},
    ]
    assert r["unexplained"] == [{"run": [junk + 1, junk + 6], "bytes": "1233ffffffff"}]


def test_init_layout(init_tune):
    """Init's data inside a layout table and play's song data in the code range outside
    every table are reported."""
    syms, r = init_tune
    lay = r["layout"]
    assert lay["init"] == {"itab": [[syms["itab"], syms["itab"] + 2]]}
    assert lay["play"] == {"code": [[syms["song"], syms["song"] + 1]]}


def test_init_runs_per_state():
    """Each song's init run counts for the state it leaves: two songs storing A leave two
    states, each with its own stored byte value and the same code."""
    psid, syms = assemble(
        fuzzplayer.HEADER + "init:\n sta which\n rts\nplay: rts\nwhich !byte 0\n}\n"
    )
    psid = psid[:0x0E] + b"\x00\x02" + psid[0x10:]
    _, states = liftcheck.song_states(psid)
    got = ledger.init_runs(psid, states)
    assert got.shape == (2, 4, 0x10000)
    assert (got[:, 0].sum(axis=1) == 2).all() and got[:, 3, syms["which"]].all()
    assert {s[syms["which"]] for s in states} == {0, 1}


def test_fill():
    """A fill run is the part of a left run of one value at least FILL long."""
    mem = np.zeros(0x10000, np.uint8)
    left = np.zeros(0x10000, bool)
    left[0x100:0x110] = True
    mem[0x100:0x110] = [1, 2] + [5] * ledger.FILL + [6] * (14 - ledger.FILL)
    got = np.flatnonzero(ledger.fill(mem, left))
    assert got.tolist() == list(range(0x102, 0x102 + ledger.FILL))
