"""Tests for tools/entries.py on a synthetic player with an entry table at its load address:
entries that set a mode play acts on later, take a parameter in A, never return, or are data
that looks like a jump into an instruction.
"""

import numpy as np
import pytest
from jennings.acme import assemble

import entries
import fuzzplayer
import ledger

PLAYER = """
    jmp init
    jmp play
sfx jmp start
mode jmp setmode
hang jmp forever
bogus !byte $4c, <(play + 1), >(play + 1)
init:
    rts
play:
    lda #$60
    jmp (vec)
normal:
    inc ticks
    rts
effect:
    inc fired
    lda #<normal
    sta vec
    lda #>normal
    sta vec+1
    rts
start:
    lda #<effect
    sta vec
    lda #>effect
    sta vec+1
    rts
setmode:
    cmp #$80
    bcs high
    sta lowval
    rts
high:
    sta highval
    rts
forever:
    jmp forever
vec !word normal
ticks !byte 0
fired !byte 0
lowval !byte 0
highval !byte 0
"""


@pytest.fixture(scope="module", name="tune")
def fixture_tune():
    """(symbols, ledger report) of the synthetic player."""
    psid, syms = assemble(fuzzplayer.HEADER + PLAYER + "\n}\n")
    return syms, ledger.report(psid)


def _entry(r, slot):
    """The entry of report `r` at `slot`."""
    return next(e for e in r["entries"] if e["slot"] == slot)


def test_found(tune):
    """The table at the load address is found slot by slot, each target named: init and
    play, code that decodes, and a target inside play's first instruction."""
    syms, r = tune
    load = syms["sfx"] - 6
    got = [(e["slot"], e["target"], e["kind"]) for e in r["entries"]]
    assert got == [
        (load, syms["init"], "init"),
        (load + 3, syms["play"], "play"),
        (syms["sfx"], syms["start"], "decodes"),
        (syms["mode"], syms["setmode"], "decodes"),
        (syms["hang"], syms["forever"], "decodes"),
        (syms["bogus"], syms["play"] + 1, "inside"),
    ]
    assert "calls" not in _entry(r, load) and "calls" not in _entry(r, load + 3)


def test_flag_then_play(tune):
    """An entry that sets a mode play reads in later calls: every call is kept, and play run
    on after it runs the code only that mode reaches."""
    syms, r = tune
    e = _entry(r, syms["sfx"])
    assert e["calls"] == 2 * len(entries.VALUES) ** 3 and not e["rejected"]
    assert syms["start"] in e["ran"] and syms["effect"] in e["after"]
    assert syms["normal"] not in e["after"]


def test_parameter(tune):
    """A parameter in A selects a path: the host values run both."""
    syms, r = tune
    e = _entry(r, syms["mode"])
    assert {syms["setmode"], syms["high"], syms["high"] - 4} <= set(e["ran"])
    assert not e["after"]


def test_rejected(tune):
    """An entry that never returns, and one that starts inside an instruction (play's
    immediate operand, an RTS), keep no call and say why."""
    syms, r = tune
    n = 2 * len(entries.VALUES) ** 3
    assert _entry(r, syms["hang"])["rejected"] == {"a call does not return": n}
    bad = _entry(r, syms["bogus"])
    assert bad["calls"] == 0
    assert bad["rejected"] == {
        f"starts ${syms['play'] + 1:04X} inside another instruction": n
    }


def test_ledger_class(tune):
    """The table's kept slots, the code entry calls run and what play runs after them are
    entry-only; the code of a call never kept stays unexplained."""
    syms, r = tune
    got = r["union"]
    assert got["entry"] == 4 * 3 + syms["forever"] - syms["effect"]
    assert got["certified"] == syms["effect"] - syms["play"]
    runs = [u["run"] for u in r["unexplained"]]
    assert [syms["hang"], syms["bogus"] + 2] in runs
    assert [syms["forever"], syms["vec"] + 1] in runs
    assert not r["candidates"]
    text = "\n".join(ledger.lines(r))
    assert (
        f"${syms['sfx']:04X} JMP ${syms['start']:04X} decodes: 250 calls kept" in text
    )


def test_vectors_and_anchors():
    """A table is found from an untouched JMP to init away from the load address, both
    ways; a target outside the image, or a byte not a JMP, ends it."""
    mem = np.zeros(0x10000, np.uint8)
    span = np.zeros(0x10000, bool)
    span[0x1000:0x1100] = True
    mem[0x1040:0x1049] = [0x4C, 0x10, 0x10, 0x4C, 0x00, 0x10, 0x4C, 0x20, 0x10]
    mem[0x1049:0x104C] = [0x4C, 0x00, 0x30]
    untouched = span.copy()
    untouched[0x1000:0x1003] = False
    got = entries.anchors(mem, span, (0x1000, 0x1010), untouched)
    assert got == [0x1000, 0x1010, 0x1040, 0x1043]
    assert entries.vectors(mem, span, got) == [0x1040, 0x1043, 0x1046]
    starts = np.zeros(0x10000, bool)
    starts[[0x1000, 0x1010]] = True
    mem[0x1000:0x1003] = [0xAD, 0x00, 0x20]
    kinds = [
        entries.kind(mem, t, [0x1000, 0x1010], untouched, starts)
        for t in (0x1000, 0x1010, 0x1001, 0x1020, 0x1080)
    ]
    assert kinds == ["init", "play", "inside", "data", "data"]
    mem[0x1080] = 0x60
    assert entries.kind(mem, 0x1080, [0, 1], untouched, starts) == "decodes"
