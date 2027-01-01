"""sidlifter/answers.py and the RAM below the C64's devices (sidlifter/transliterate.py)."""

import pytest
from deity_informant import underlay
from pypsid import write_psid
from vagrant_moses.memmap import VOLATILE

from sidlifter import (
    runscope,
    sidtrace,
    transliterate,
)
from sidlifter.answers import Answers

PLAY = 0x1001
CALLS = 6


def _tune(*play):
    """A PSID whose init returns at once and whose play is the bytes `play`."""
    image = bytes([0x60, *play])
    return write_psid(load=0x1000, init=0x1000, play=PLAY, image=image)


def _heard(data, seed=0, **kw):
    one = Answers(seed)
    sidtrace.trace_psid(data, CALLS, observe=one, **kw)
    return one.accesses(CALLS + 1)


@pytest.mark.parametrize("low", [0x1B, 0x12])
def test_players_of_other_speeds_read_alike(low):
    """lda $d41b (or the raster line): sta $d400: rts, and the same after a delay."""
    page = 0xD4 if low == 0x1B else 0xD0
    read = [0xAD, low, page, 0x8D, 0x00, 0xD4, 0x60]
    slow = [0xA2, 0x40, 0xCA, 0xD0, 0xFD, *read]
    # voice 3 as noise at full rate, so the oscillator moves
    noise = [0xA9, 0xFF, 0x8D, 0x0F, 0xD4, 0xA9, 0x80, 0x8D, 0x12, 0xD4]
    one, two = _tune(*noise, *read), _tune(*noise, *slow)
    assert sidtrace.trace_psid(one, CALLS) != sidtrace.trace_psid(two, CALLS)
    assert _heard(one) == _heard(two) != _heard(one, 1)


#: lda $d41b: sta $d400: lda #$28: sta $d412: lda $d41b: sta $d401: rts
ORDER = bytes.fromhex("ad1bd48d00d4a9288d12d4ad1bd48d01d460")
#: Players of ORDER's writes that read otherwise: ahead of a write, the other register, twice.
OTHERWISE = {
    "early": "ad1bd48d00d4ad1bd4a2288e12d48d01d460",
    "other register": "ad1bd48d00d4a9288d12d4ad1cd48d01d460",
    "twice": "ad1bd4ad1bd48d00d4a9288d12d4ad1bd48d01d460",
    "none": "a9008d00d4a9288d12d4a9008d01d460",
}


def _compared(monkeypatch, one, two, **kw):
    """`sidtrace.compare` of the player `one` with the player `two` as its build."""

    def trace(data, *args, sid_model, **kw):
        del sid_model
        return sidtrace.trace_psid(data, *args, **kw)

    monkeypatch.setattr(sidtrace, "trace_prg", trace)
    return sidtrace.compare(_tune(*one), _tune(*two), CALLS, 0, **kw)


def test_reads_are_compared_in_order(monkeypatch):
    """Two reads and three writes a call, made alike."""
    frames, accesses, bad = _compared(monkeypatch, ORDER, ORDER)
    assert (frames, accesses, bad) == (CALLS, 5 * CALLS, None)


@pytest.mark.parametrize("name", OTHERWISE)
def test_other_reads_differ_whatever_they_answer(monkeypatch, name):
    """A player reading otherwise, though every read answers 0 and the writes are the same."""
    monkeypatch.setattr("sidlifter.answers.zlib.crc32", lambda _: 0)
    other = bytes.fromhex(OTHERWISE[name])
    assert _compared(monkeypatch, ORDER, other)[2] is not None


def test_a_dropped_read_is_not_compared(monkeypatch):
    """lda $d41b: lda #1: sta $d400: rts, played without its read."""
    reads, none = bytes.fromhex("ad1bd4a9018d00d460"), bytes.fromhex("a9018d00d460")
    assert _compared(monkeypatch, reads, none)[2] is not None
    assert _compared(monkeypatch, reads, none, dropped=(PLAY,))[2] is None


def test_a_read_modify_write_writes_back_what_it_read():
    """inc $d400: rts."""
    calls = _heard(_tune(0xEE, 0x00, 0xD4, 0x60))[1:]
    assert all(b == (0, (a[1] + 1) & 0xFF) for a, b in calls)


#: lda #$34: sta $01: lda $d508: inc $d508: tax: lda #$37: sta $01: stx $d400: rts
BELOW = bytes.fromhex("a9348501ad08d5ee08d5aaa93785018e00d460")


def test_ram_below_the_devices_is_memory():
    """A load where the port maps RAM is no device read, for replay or certification."""
    data = _tune(*BELOW)
    first, *calls = _heard(data)[1:]
    assert calls == [[(0, (first[0][1] + k) & 0xFF)] for k in range(1, CALLS)]
    states = transliterate.song_states(data)
    held = runscope.Held(runscope.CALLS, (CALLS,))
    facts = transliterate.play_facts(states, PLAY, held)
    at = {k[0]: v for k, v in facts.bank_accesses.items() if 0xD508 in v}
    assert set(at) == {0x1005, 0x1008}
    assert not underlay.uses_ram([facts], underlay.Port(frozenset(range(8))), VOLATILE)
    assert underlay.uses_ram([facts], transliterate.C64, VOLATILE)


@pytest.mark.parametrize("addr", [0xD012, 0xD41B, 0xD41C, 0xD43B, 0xD7FC])
def test_ram_below_a_readable_register_holds_what_was_loaded(addr):
    """lda #$34: sta $01: ldx addr: lda #$37: sta $01: stx $d400: rts, on two loaded bytes."""
    load = "ae" + addr.to_bytes(2, "little").hex()
    data = _tune(*bytes.fromhex(f"a9348501{load}a93785018e00d460"))
    for value in (0x1F, 0xE0):
        assert _heard(data, poke={addr: value})[1:] == [[(0, value)]] * CALLS


def test_init_replays_device_writes_alone():
    """Init stores to the RAM below the SID, then to the SID."""
    init = [0xA9, 0x34, 0x85, 0x01, 0x8D, 0x00, 0xD5, 0xA9, 0x37, 0x85, 0x01]
    init += [0x8D, 0x18, 0xD4, 0x60]
    data = write_psid(load=0x1000, init=0x1000, play=0x100E, image=bytes(init))
    (state,) = transliterate.song_states(data)
    assert [x[:2] for x in state.io] == [(0xD418, 0x37)]


def test_a_device_write_leaves_the_ram_below():
    """RAM stored below the SID reads back after a write to the SID, in a replay and in the
    state init leaves."""
    # lda #$34: sta $01: lda #x: sta $d418: lda #$37: sta $01: lda #y: sta $d418
    both = "a9348501a9{:02x}8d18d4a9378501a9{:02x}8d18d4"
    init = bytes.fromhex(both.format(5, 6) + "60")
    # lda #$34: sta $01: ldx $d418: lda #$37: sta $01: stx $d400: rts
    play = bytes.fromhex("a9348501ae18d4a93785018e00d460")
    code = init + bytes.fromhex(both.format(7, 8)) + play
    data = write_psid(load=0x1000, init=0x1000, play=0x1000 + len(init), image=code)
    (state,) = transliterate.song_states(data)
    assert state.memory[0xD418] == 5 and [x[1] for x in state.io] == [6]
    assert _heard(data)[1:] == [[(0x18, 8), (0, 7)]] * CALLS
