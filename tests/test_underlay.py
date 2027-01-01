"""Tests for tunes that use both a device and the RAM below it, told apart by the 6510 port."""

from deity_informant_evidence import runfacts
from deity_informant import underlay
from deity_informant.smc.asm import assemble
from pypsid import write_psid
import pytest

from test_interrupt_play import tune

from sidlifter import (
    hvsc_replay,
    runscope,
    transliterate,
)

CALLS = 12
SID = frozenset({0xD400, 0xD401})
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
#: The fill through a pointer.
POINTED = """
    stx keep
    ldy keep
    adc ($fb),y
    sta ($fb),y"""
#: Sets that pointer.
POINT = "lda #0\n sta $fb\n lda #$d4\n sta $fc\n"
#: One store that finds the port's I/O mapped in and out by turns.
BOTH = """
    lda #$34
    sta $01
    jsr put
    lda #$37
    sta $01
    inc count
    lda $1100
put:
    sta $d400
    rts
count: .byte 0
"""


def _tune(text, load=0x1000):
    """(the PSID whose play is `text` and whose init returns at once, its labels)."""
    image, labels = assemble(f"init:\n rts\nplay:\n{text}", load)
    image = bytes(image)
    if len(image) == 0x10000:
        image = image[load:].rstrip(b"\0") + bytes(4)
    return write_psid(load=load, init=load, play=load + 1, image=image), labels


def _shadow(fill=FILL, more="", first=""):
    return _tune(first + SHADOW.format(fill=fill, more=more))


def _facts(data, calls=CALLS):
    """(the start states of `data`, play's facts over `calls`, its `transliterate.under`)."""
    states = transliterate.song_states(data)
    held = transliterate.play_scope(states, data, scope=runscope.Asked(calls=calls))
    play = transliterate.psid_parts(data)[2]
    facts = transliterate.play_facts(states, play, held)
    return states, facts, transliterate.under(states, play, held, facts)


def _replayed(path, data, scope):
    """The C of `data` over `scope`, which makes the original's SID writes."""
    c, h, info = transliterate.transliterate(
        data, "lift.h", info_path=path / "info.json", scope=scope
    )
    (path / "lift.c").write_text(c, encoding="utf-8")
    (path / "lift.h").write_text(h, encoding="utf-8")
    assert hvsc_replay.play(path, data, [CALLS])["outcome"] == hvsc_replay.OK
    assert h == info["headers"][0]
    return c, info["memory"]


def _calls(code):
    """The device functions called by the indented lines of C."""
    inner = (
        line for line in code.split("\n") if line.startswith(" ") and "io_" in line
    )
    return ["io_" + line.rpartition("io_")[2].partition("(")[0] for line in inner]


@pytest.mark.parametrize("scope", [runscope.Asked(calls=CALLS), None])
def test_a_shadow_below_the_sid_is_memory(tmp_path, scope):
    """The C keeps the shadow in memory at its own address and makes the original's SID
    writes, whether the facts hold over some calls or every one."""
    c, memory = _replayed(tmp_path, _shadow()[0], scope)
    assert _calls(c) == ["io_write", "io_write"]
    assert any(lo <= 0xD400 <= hi for lo, hi in memory.values())


def test_a_shadow_through_a_pointer_is_memory(tmp_path):
    """No operand names the RAM."""
    data, _ = _shadow(POINTED, "    rts\nkeep: .byte 0", POINT)
    c, _ = _replayed(tmp_path, data, runscope.Asked(calls=CALLS))
    assert _calls(c).count("io_write") == 2


def test_the_facts_tell_the_two_apart():
    """The same addresses are the device's by one instruction and RAM by another."""
    _, facts, _ = _facts(_shadow()[0])
    ram, io = set(), set()
    for (_, _, value), at in facts.bank_accesses.items():
        (io if value in transliterate.C64.io else ram).update(at & SID)
    assert ram == io == SID


def test_a_tune_that_keeps_io_in_has_flat_facts():
    """Its facts take every device's address for the device's."""
    _, facts, under = _facts(_tune("inc $1100\n lda $1100\n sta $d400\n rts")[0])
    assert facts.banks is None
    assert not underlay.uses_ram(under.runs, under.port, transliterate.VOLATILE)


def test_each_call_is_entered_with_the_drivers_port():
    """Play that leaves I/O out writes the device again in the next call: the driver has set
    the port, so that write is a device's."""
    data, _ = _tune("inc $1100\n lda $1100\n sta $d400\n lda #$34\n sta $01\n rts")
    states, facts, under = _facts(data)
    assert facts.banks is None
    images = [s.memory for s in states]
    assert underlay.below(images, facts, under, transliterate.VOLATILE) is None


@pytest.mark.parametrize("scope", [runscope.Asked(calls=CALLS), None])
def test_facts_that_show_the_port_need_no_mapped_orbit(orbits, scope):
    """Over some calls or every one, play that leaves the devices in is run once, flat."""
    data, _ = _tune("inc $1100\n lda $1100\n sta $d400\n rts")
    states = transliterate.song_states(data)
    held = transliterate.play_scope(states, data, scope=scope)
    play = transliterate.psid_parts(data)[2]
    assert transliterate.play_facts(states, play, held).banks is None
    assert not orbits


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

    def runs(images, play, port, calls):
        asked.append(calls)
        return run(images, play, port, calls)

    transliterate._runs.cache_clear()  # pylint: disable=protected-access
    monkeypatch.setattr(underlay, "runs", runs)
    return asked


def test_another_refusal_is_kept(orbits):
    """Play that loads a device, its port left alone, is refused over every call, with no
    orbit of every call run."""
    data, _ = _tune("lda $d012\n sta $d400\n rts")
    with pytest.raises(runfacts.Unproven, match="loads a volatile address"):
        _facts(data, None)
    assert orbits and None not in orbits


def test_a_port_the_facts_follow_needs_no_orbit(orbits):
    """The certified transfers show I/O in at every use of the SID."""
    data, _ = _tune(
        "ldx #$34\n stx $01\n inc $1100\n ldy #$37\n sty $01\n sty $d400\n rts"
    )
    assert _facts(data, None)[1].banks is None and not orbits


@pytest.mark.parametrize(
    "text, mapped",
    [
        ("lda #$34\n nop\n sta $01\n sta $d400\n lda #$37\n sta $01\n sta $d400", True),
        ("lda #$2f\n sta $00\n sta $d400", False),
    ],
    ids=["value", "direction"],
)
def test_a_port_the_facts_do_not_follow_takes_the_orbit(orbits, text, mapped):
    """A value the instruction before the store does not load, and one by the direction."""
    facts = _facts(_tune(f"{text}\n rts")[0], None)[1]
    assert None in orbits and (facts.banks is not None) == mapped


def test_one_store_reaches_both_by_the_port(tmp_path):
    """The C tests the port the driver's entry sets."""
    _replayed(tmp_path, _tune(BOTH)[0], runscope.Asked(calls=CALLS))
