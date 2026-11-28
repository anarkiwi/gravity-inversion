"""Tests for tools/ledger.py on synthetic PSIDs with a byte of each class: code the song runs,
code only forcing runs, code only a patched run runs, a jump table, song data, state, init's
code, state and data, fill, unrun code and an unread table."""

import json

import numpy as np
import pytest
from jennings.acme import assemble

import fuzzplayer
import ledger
import liftcheck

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
    """Init's code is init's; the unread table and the cell only a forced run stores are
    never touched and no transfer enters them; inside the layout only the table is."""
    _, syms, r = tune
    lo, at = syms["unused"], syms["extra"]
    assert r["union"]["init"] == 1 and not r["fill"] and not r["candidates"]
    assert r["unexplained"] == [
        {"run": [lo, lo + 2], "bytes": "090909"},
        {"run": [at, at], "bytes": "00"},
    ]
    assert r["layout"] == {
        "untouched": {"unused": [[lo, lo + 2]]},
        "init": {},
        "play": {},
    }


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


def _voice3():
    """(ledger report, symbols) of the player copying voice 3 to the SID."""
    psid, syms = assemble(fuzzplayer.HEADER + VOICE3 + "\n}\n")
    return ledger.report(psid), syms


def test_hardware():
    """A tune copying voice 3 to the SID is accounted for; one reading a timer it copies is
    certified input-independent; one branching on a timer is accounted for from its plain
    run, and says why."""
    r, _ = _voice3()
    assert r["union"]["certified"] == 7 and r["union"]["init"] == 1
    assert not r["candidates"] and not r["unexplained"]
    psid, syms = assemble(fuzzplayer.hardware("timer_reset"))
    r = ledger.report(psid)
    assert "uncertified" not in r and r["hardware"] == "independent"
    assert r["reads"] == [[syms["play"], 0xDC04]]
    psid, _ = assemble(fuzzplayer.hardware("branch"))
    r = ledger.report(psid)
    assert r["hardware"] == "dependent" and "depends on input" in r["uncertified"]
    assert r["union"]["certified"] > 0 and r["dependent"][0]["steers"] == "branch"


@pytest.mark.xfail(
    strict=True, reason="jennings 0.27.2 holds the flags at play's return as state"
)
def test_voice3_independent():
    """A tune copying voice 3 to the SID, its flags left at play's return, is certified
    input-independent."""
    r, syms = _voice3()
    assert "uncertified" not in r and r["reads"] == [[syms["play"], 0xD41C]]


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
    assert "synthetic: certified" in text and "layout untouched in unused" in text
    path.with_suffix(".json").write_text("{}", "utf-8")
    bare = tmp_path / "noplain.sid"
    bare.write_bytes(assemble(fuzzplayer.HEADER + NOPLAIN + "\n}\n")[0])
    assert ledger.main([str(path), str(bare), "--jobs", "1"]) == 0
    text = capsys.readouterr().out
    assert "layout untouched" not in text
    r = ledger.report(bare.read_bytes())
    assert f"noplain: {r.get('uncertified', 'certified')}" in text and "union" in r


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
    """Unrun code an init branch enters is a candidate naming the branch, ending at an exit
    or where it joins run code; a target decoding into BRK or illegal opcodes or into data
    leaves its run unexplained."""
    syms, r = init_tune
    rare, lone = syms["rare"], syms["lone"]
    assert r["candidates"] == [
        {
            "run": [rare, rare + 2],
            "from": [f"${syms['b1']:04X} BEQ ${rare:04X}"],
            "decoded": 1,
            "end": "joins",
        },
        {
            "run": [lone, lone + 3],
            "from": [f"${syms['b4']:04X} BEQ ${lone:04X}"],
            "decoded": 2,
            "end": "stop",
        },
    ]
    junk, half = syms["junk"], syms["half"]
    assert r["unexplained"] == [
        {"run": [half, half], "bytes": "ea"},
        {"run": [junk, junk + 6], "bytes": "021233ffffffff"},
    ]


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


def test_transfers_and_fill():
    """Direct transfers are both sides of branches and JMP and JSR operands only; a fill run is the
    part of a left run of one value at least FILL long."""
    mem = np.zeros(0x10000, np.uint8)
    mem[0x10:0x19] = [0x20, 0x00, 0x30, 0x4C, 0x34, 0x12, 0xD0, 0xFE, 0xEA]
    starts = np.zeros(0x10000, bool)
    starts[[0x10, 0x13, 0x16, 0x18]] = True
    src, dst = ledger.transfers(mem, starts)
    assert src.tolist() == [0x10, 0x13, 0x16, 0x16]
    assert dst.tolist() == [0x3000, 0x1234, 0x16, 0x18]
    left = np.zeros(0x10000, bool)
    left[0x100:0x110] = True
    mem[0x100:0x110] = [1, 2] + [5] * ledger.FILL + [6] * (14 - ledger.FILL)
    got = np.flatnonzero(ledger.fill(mem, left))
    assert got.tolist() == list(range(0x102, 0x102 + ledger.FILL))
