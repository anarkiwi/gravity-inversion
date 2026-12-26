"""Tests for tools/underlay.py: tunes that use both a device and the RAM below it."""

import re

from awhbitahl import facts as run_facts
from awhbitahl import runfacts
from deity_informant.smc.asm import assemble
import numpy as np
from pypsid import write_psid
import pytest

import hvsc_replay
import runscope
import transliterate
import underlay
from test_interrupt_play import tune

CALLS = 12
#: Play fills a shadow of voice 1 below the SID, reads it back there, and in the next call
#: writes what it read to the SID.
SHADOW = """
    lda copy
    sta $d400
    lda copy+1
    sta $d401
    lda #$34
    sta $01
    inc $d400
    ldx #1
fill:
    lda count
{fill}
    dex
    bpl fill
    ldx #1
back:
    lda $d400,x
    sta copy,x
    dex
    bpl back
    lda #$37
    sta $01
    inc count
{more}
    rts
count: .byte 3
copy: .byte 0, 0
"""
FILL = "adc $d400,x\n sta $d400,x"
#: One store that finds the port's I/O mapped in and out by turns.
BOTH = """
    lda #$34
    sta $01
    jsr put
    lda #$37
    sta $01
put:
    sta $d400
    rts
"""


def _tune(text, load=0x1000):
    """(the PSID whose play is `text` and whose init returns at once, its labels)."""
    image, labels = assemble(f"init:\n rts\nplay:\n{text}", load)
    image = bytes(image)
    if len(image) == 0x10000:
        image = image[load:].rstrip(b"\0") + bytes(4)
    return write_psid(load=load, init=load, play=load + 1, image=image), labels


def _shadow(fill=FILL, more=""):
    return _tune(SHADOW.format(fill=fill, more=more))


def _separated(data, calls=CALLS):
    states = transliterate.song_states(data)
    held = transliterate.play_scope(states, data, scope=runscope.Asked(calls=calls))
    load, _, play, image = transliterate.psid_parts(data)
    return transliterate.separated(states, data, play, held, load + len(image))


@pytest.mark.parametrize("scope", [runscope.Asked(calls=CALLS), None])
def test_a_shadow_below_the_sid_is_memory(tmp_path, scope):
    """The C keeps the shadow in memory and makes the original's SID writes, whether the
    facts hold over some calls or every one."""
    data, _ = _shadow()
    path = tmp_path / "info.json"
    c, h, info = transliterate.transliterate(
        data, "lift.h", info_path=path, scope=scope
    )
    (tmp_path / "lift.c").write_text(c, encoding="utf-8")
    (tmp_path / "lift.h").write_text(h, encoding="utf-8")
    assert hvsc_replay.play(tmp_path, data, [CALLS])["outcome"] == hvsc_replay.OK
    calls = re.findall(r"^ .*(io_\w+)\(", c, re.M)
    assert calls == ["io_write", "io_write"]
    moved = info["underlay"]
    assert moved["from"] == [0xD400, 0xD401]
    assert (moved["to"][0] - moved["from"][0]) % 0x100 == 0


def test_only_the_accesses_with_io_out_move():
    """The instructions that always run with I/O out take the RAM's new address, those that
    always run with it in the device's."""
    data, _ = _shadow()
    (state,), facts, moved = _separated(data)
    to = moved.to().tolist()
    for (pc, _), at in facts.accesses.items():
        if at & {0xD400, 0xD401, *to}:
            assert at <= ({*to} if pc in moved.insns else {0xD400, 0xD401})
    assert {0xD400, 0xD401} <= set().union(*facts.accesses.values())
    assert set(to) <= set(state.stored)
    assert not underlay.DEVICE[to].any()


def test_a_tune_that_keeps_io_in_is_left_alone():
    """Its states are the ones given."""
    data, _ = _tune("inc $1100\n lda $1100\n sta $d400\n rts")
    states = transliterate.song_states(data)
    held = transliterate.play_scope(states, data, scope=runscope.Asked(calls=CALLS))
    got, _, moved = transliterate.separated(states, data, 0x1001, held, 0x1010)
    assert got is states and moved is None


@pytest.mark.parametrize(
    "text, why",
    [
        (BOTH, "the device too, by the port"),
        (SHADOW.format(fill="sta ($fb),y", more=""), "its address is no operand"),
        (SHADOW.format(fill=FILL, more="inc back+2\n dec back+2"), "data or code"),
    ],
    ids=["both", "pointer", "patched"],
)
def test_what_no_operand_separates_is_refused(text, why):
    """A store that reaches the device or the RAM by the port, a pointer to it, and an operand
    play stores to."""
    point = "ldy #0\n sty $fb\n lda #$d4\n sta $fc\n"
    data, _ = _tune(point + text)
    with pytest.raises(runfacts.Unproven, match=re.escape(why)):
        _separated(data)


def test_each_call_is_entered_with_the_drivers_port():
    """Play that leaves I/O out writes the device again in the next call: the driver has set
    the port, so that write is a device's and nothing moves."""
    data, _ = _tune("inc $1100\n lda $1100\n sta $d400\n lda #$34\n sta $01\n rts")
    states, _, moved = _separated(data)
    assert moved is None
    (facts,) = underlay.runs((states[0].memory,), 0x1001, (CALLS,))
    assert underlay.sites([facts])[1][0x1007] == {0xD400}
    assert min(facts.executed) == 0x1001


def test_ram_that_is_code_is_refused():
    """Play reads an instruction it runs below a device it also writes."""
    text = """
    lda #$34
    sta $01
    jsr below
    lda below
    ldx #$37
    stx $01
    sta below
    rts
    .byte {gap}
below:
    rts
"""
    data, _ = _tune(text.format(gap=", ".join(["0"] * 32)), 0xCFE0)
    with pytest.raises(runfacts.Unproven, match="but it is code"):
        _separated(data)


def test_the_port_is_followed_into_code_no_song_runs():
    """A synthetic path from where I/O is out may not name the device, one from where it is in
    may, and one after a store to the port may not."""
    data, _ = _shadow()
    states = transliterate.song_states(data)
    ran = underlay.runs((states[0].memory,), 0x1001, (CALLS,))
    held = ran[0].banks
    out = next(pc for pc, banks in held.items() if banks == {4})
    within = next(pc for pc, banks in held.items() if banks == {7})
    sid = frozenset({0xD400})
    new = {
        (0x3000, True): sid,
        (0x3003, True): sid,
        (0x3006, True): frozenset({1}),
        (0x3008, True): sid,
        (0x300B, False): frozenset({0x2000}),
    }
    facts = run_facts.Facts(
        accesses=new,
        executed=frozenset(pc for pc, _ in new),
        edges=frozenset(
            [
                (out, 0x3000),
                (within, 0x3003),
                (0x3003, 0x3006),
                (0x3006, 0x3008),
                (0x3008, 0x300B),
            ]
        ),
    )
    left = underlay.unplaced((states[0].memory,), ran, facts)
    assert left == {0x3000, 0x3008}
    kept = underlay.without(facts, left)
    assert kept.executed == {0x3003, 0x3006, 0x300B}
    assert {pc for pc, _ in kept.accesses} == kept.executed
    assert (0x3006, 0x3008) in kept.edges and (0x3008, 0x300B) not in kept.edges


def test_no_room_is_refused():
    """The RAM needs a page of its own."""
    data, _ = _shadow()
    images = (transliterate.song_states(data)[0].memory,)
    ran = underlay.runs(images, 0x1001, (CALLS,))
    found = underlay.below(ran, underlay.DEVICE)
    insns = underlay.separable(images, ran, found)
    with pytest.raises(runfacts.Unproven, match="no memory is free"):
        underlay.place(insns, found, ran, np.ones(0x10000, bool), 0x1100)


def test_an_interrupt_player_is_left_to_the_timed_lift(capsys):
    """A store below the SID is none of the machine's SID writes, so the player of a tune its
    interrupts call is refused."""
    raw = tune(play="a934 8501 8d00d4 a937 8501 ee0011 ad0011 8d00d4 60")
    asked = runscope.Asked(calls=CALLS)
    assert transliterate.called(raw, asked) == (None,) * 4
    assert "refused: song 0: differs" in capsys.readouterr().err


@pytest.fixture(name="orbits")
def fixture_orbits(monkeypatch):
    """The calls of each banked orbit asked for."""
    asked, run = [], underlay.runs

    def runs(images, play, calls):
        asked.append(calls)
        return run(images, play, calls)

    monkeypatch.setattr(underlay, "runs", runs)
    return asked


def test_another_refusal_is_kept(orbits):
    """Play that loads a device, its port left alone, is refused over every call as before,
    with no orbit of every call run."""
    data, _ = _tune("lda $d41b\n sta $d400\n rts")
    with pytest.raises(runfacts.Unproven, match="loads a volatile address"):
        _separated(data, None)
    assert orbits and None not in orbits


@pytest.mark.parametrize(
    "text",
    [
        "lda #$35\n sta $01\n sta $d400\n lda #$37\n sta $01\n rts",
        "sta $d400\n lda $01\n pha\n lda #$35\n sta $01\n dec $01\n inc $1100\n"
        " inc $01\n sta $d401\n pla\n sta $01\n rts",
        "ldx #$34\n stx $01\n inc $1100\n ldy #$37\n sty $01\n sty $d400\n rts",
    ],
    ids=["roms", "steps", "constants"],
)
def test_a_port_the_facts_follow_needs_no_orbit(orbits, text):
    """The certified transfers show I/O in at every use of the SID."""
    data, _ = _tune(text)
    assert _separated(data, None)[2] is None and not orbits


def test_a_port_the_facts_do_not_follow_takes_the_orbit(orbits):
    """A value the instruction before the store does not load, and one by the direction."""
    for text in (
        "lda #$34\n nop\n sta $01\n sta $d400\n lda #$37\n sta $01\n sta $d400\n rts",
        "lda #$2f\n sta $00\n sta $d400\n rts",
    ):
        orbits.clear()
        _separated(_tune(text)[0], None)
        assert None in orbits
