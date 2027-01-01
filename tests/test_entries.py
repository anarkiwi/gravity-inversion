"""Tests for sidlifter/entries.py on a synthetic player with an entry table at its load address:
entries that set a mode play acts on later, take a parameter in A, never return, or are data
that looks like a jump into an instruction.
"""

import pytest
from deity_informant_evidence import runfacts
from jennings.acme import assemble
from vagrant_moses.memmap import VOLATILE

from sidlifter import (
    entries,
    fuzzplayer,
    ledger,
    liftcheck,
    runscope,
)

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
    """(PSID, symbols, ledger report) of the synthetic player."""
    psid, syms = assemble(fuzzplayer.HEADER + PLAYER + "\n}\n")
    return psid, syms, ledger.report(psid)


def _entry(r, slot):
    """The entry of report `r` at `slot`."""
    return next(e for e in r["entries"] if e["slot"] == slot)


def test_found(tune):
    """The table at the load address is found slot by slot, each target named: the header's
    init and play, and the others by whether play's runs execute them."""
    psid, syms, _ = tune
    load = syms["sfx"] - 6
    got = [(e["slot"], e["target"], e["kind"]) for e in entries.found(psid)]
    assert got == [
        (load, syms["init"], "init"),
        (load + 3, syms["play"], "play"),
        (syms["sfx"], syms["start"], "unrun"),
        (syms["mode"], syms["setmode"], "unrun"),
        (syms["hang"], syms["forever"], "unrun"),
        (syms["bogus"], syms["play"] + 1, "unrun"),
    ]
    kinds = {e["slot"]: e["kind"] for e in entries.found(psid, {syms["start"]})}
    assert kinds[syms["sfx"]] == "code" and kinds[syms["mode"]] == "unrun"


def test_run(tune):
    """Each entry but init and play is certified from the song states with A = 0: the code it
    runs beyond play's, or why it is unproven; an entry that never returns is unproven.
    """
    psid, syms, _ = tune
    play, states = liftcheck.song_states(psid)
    executed = set(runfacts.certify(states, play, VOLATILE).executed)
    scope = runscope.Held(runscope.FOREVER)
    got = entries.run(states, entries.found(psid, executed), scope, executed)
    assert set(got) == {syms[k] for k in ("sfx", "mode", "hang", "bogus")}
    assert syms["start"] in got[syms["sfx"]]["ran"]
    assert syms["setmode"] in got[syms["mode"]]["ran"]
    assert syms["high"] not in got[syms["mode"]]["ran"]
    assert got[syms["hang"]]["unproven"].endswith(": call 0 ends Cycles")
    assert syms["play"] not in got[syms["bogus"]]["ran"]


def test_ledger_class(tune):
    """The table's slots the entries run and the code they run beyond play are entry bytes;
    code no certified entry runs stays unexplained, the table itself unrun code."""
    _, syms, r = tune
    assert _entry(r, syms["sfx"])["ran"] == 6 and "unproven" in _entry(r, syms["hang"])
    runs = [u["run"] for u in r["unexplained"]]
    assert [syms["effect"], syms["start"] - 1] in runs
    assert [syms["sfx"] - 6, syms["sfx"] - 1] in [c["run"] for c in r["candidates"]]
    text = "\n".join(ledger.lines(r))
    assert f"${syms['sfx']:04X} JMP ${syms['start']:04X} unrun: 6 instructions" in text
