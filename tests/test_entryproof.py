"""Tests for sidlifter/entryproof.py: which calls are proved to leave the driver's entry alone."""

from deity_informant_evidence import runfacts
from pypsid import write_psid
import pytest

from sidlifter import (
    entryproof,
    runscope,
    transliterate,
)

#: stx $d400, which reads the X the driver enters play with.
READS = "8e00d4"


def _tune(play, init="a219a007", calls=200):
    """(data, start states, scope, facts) of a tune whose play reads its X."""
    code = bytes.fromhex(init + "60")
    at = 0x1000 + len(code)
    image = code + bytes.fromhex(READS + play)
    data = write_psid(load=0x1000, init=0x1000, play=at, image=image)
    states = transliterate.song_states(data)
    scope = transliterate.play_scope(
        states, data, scope=runscope.Asked("calls", calls=calls)
    )
    return data, states, scope, transliterate.play_facts(states, at, scope)


def _proved(play, init="a219a007"):
    data, states, _, facts = _tune(play, init)
    return entryproof.alike(data, 0, facts, entryproof.depth(facts, states))


@pytest.mark.parametrize(
    "play",
    [
        "60",  # rts
        "48a900856068 60",  # pha: lda #0: sta $60: pla: rts
        "a21ca0ff60",  # ldx #$1c: ldy #$ff: rts
        "a9358501a937850160",  # lda #$35: sta $01: lda #$37: sta $01: rts
        "082860",  # php: plp: rts
        "4808286860",  # pha: php: plp: pla: rts
        "08486828486860",  # php: pha: pla: plp: pha: pla: rts, one slot of both
    ],
)
def test_a_call_that_leaves_the_driver_alone_is_proved(play):
    """Balanced pushes, registers and the bank are play's own."""
    assert _proved(play)


@pytest.mark.parametrize(
    "play",
    [
        "babd050160",  # tsx: lda $0105,x: rts
        "ba9a60",  # tsx: txs: rts
        "587860",  # cli: sei: rts
        "a900482860",  # lda #0: pha: plp: rts
        # inc $60: lda $60: and #1: beq out: pha: plp: rts: out: php: plp: rts
        "e660a5602901f003482860082860",
        "0828a900482860",  # php: plp: lda #0: pha: plp: rts
        "a9018df00160",  # lda #1: sta $01f0: rts
        "a9408d04dc60",  # lda #$40: sta $dc04: rts
        "ad0ddc60",  # lda $dc0d: rts
        "a9008d1ad060",  # lda #0: sta $d01a: rts
        "a9008d5ad060",  # the same register's mirror
        "a9ff850060",  # lda #$ff: sta $00: rts
        "a9ea8d140360",  # lda #$ea: sta $0314: rts
        "a9008d000460",  # lda #0: sta $0400, the driver's page: rts
    ],
)
def test_a_call_that_may_reach_the_driver_is_not_proved(play):
    """The frame, the driver, its vectors and its interrupts are not."""
    assert not _proved(play)


def test_what_init_leaves_running_is_not_proved():
    """An NMI of the second CIA runs code the facts of play hold nothing of."""
    init = "a9818d0ddda219a007"  # lda #$81: sta $dd0d
    assert not _proved("60", init)


def test_facts_without_stack_heights_or_room_prove_nothing():
    """The stack a call takes has to be known and to fit."""
    data, states, _, facts = _tune("4868 60")
    room = entryproof.depth(facts, states)
    assert room == entryproof.PUSHED + 1
    assert not entryproof.alike(data, 0, facts, 0x100)
    vars(facts)["heights"] = None
    assert entryproof.depth(facts, states) is None


def test_only_calls_not_proved_alike_are_played(monkeypatch):
    """Calls past the first are played on the machine where the proof fails alone."""
    asked, real = [], transliterate.play_entry

    def played(raw, song, *calls):
        asked.append(calls)
        return real(raw, song, *calls)

    monkeypatch.setattr(transliterate, "play_entry", played)
    for play, want in (("60", [()]), ("babd050160", [(), (200,)])):
        asked.clear()
        data, states, scope, facts = _tune(play)
        transliterate.driven(states, data, (), scope, facts)
        assert asked == want


def test_play_that_ends_its_calls_late_is_still_refused():
    """Play that turns the raster interrupt off at its hundredth call, past those always
    played, is entered no more."""
    # inc $60: lda $60: cmp #100: bne out: lda #0: sta $d01a: out: rts
    stops = "e660a560c964d005a9008d1ad060"
    data, states, scope, facts = _tune(stops, "a219a007a9008560")
    with pytest.raises((ValueError, runfacts.Unproven), match="entered play"):
        transliterate.driven(states, data, (), scope, facts)
