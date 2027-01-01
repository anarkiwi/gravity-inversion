"""Tests for the generic parts of sidlifter/sidtrace.py."""

import hashlib
import pathlib

import numpy as np
import pytest
from deity_informant_evidence import runfacts
from pypsid import write_psid
from pysidtracker.emu import SidWriteLog, wire_mpu
from pysidtracker.survey import hvsc_capture
from vagrant_moses.memmap import PAL

from sidlifter import (
    runscope,
    sidtrace,
    transliterate,
)

# voice 3 at full rate, every control bit then sawtooth: its osc3 read differs by SID model
OSC3 = bytes.fromhex("a9ff8d0ed48d0fd48d12d4a9208d12d4eaeaad1bd48d00d460")


def _code_psid(code, load=0x1000, **kw):
    """PSID with `code` at `load`: init and play at its start, one subtune."""
    return write_psid(load=load, init=load, play=load, image=bytes(code), **kw)


def test_raster_and_poke():
    """Init may wait for a raster line; poked RAM is read back."""
    wait = [0xA9, 0xFC, 0xCD, 0x12, 0xD0, 0xD0, 0xFB]  # lda #$fc: cmp $d012: bne
    copy = [0xAD, 0x00, 0xC0, 0x8D, 0x00, 0xD4, 0x60]  # lda $c000: sta $d400: rts
    data = _code_psid(wait + copy)
    assert sidtrace.trace_psid(data, 0, poke={0xC000: 7}) == [[(0, 7)]]


def _hvsc(tmp_path, data, lengths):
    docs = tmp_path / "DOCUMENTS"
    docs.mkdir(exist_ok=True)
    md5 = hashlib.md5(data).hexdigest()
    (docs / "Songlengths.md5").write_text(f"; x\n{md5}={lengths}\n", encoding="latin-1")
    return tmp_path


def test_song_calls(tmp_path):
    """HVSC lengths become play calls at the tune's measured cadence (PAL frames here;
    tunes/automatas checks a CIA tune)."""
    vbi = _code_psid([0x60])
    assert sidtrace.song_calls(vbi, 0, _hvsc(tmp_path, vbi, "0:10")) == int(
        10 * PAL.clock_hz / PAL.cycles_per_frame
    )


def test_songs():
    """1-based HVSC subtune specs become 0-based subtunes."""
    data = _code_psid([0x60], songs=4)
    assert sidtrace.songs("all", data) == [0, 1, 2, 3]
    assert sidtrace.songs("1,3-4", data) == [0, 2, 3]


def test_song_states_in_the_songs_order():
    """Each song's state is init's from the song as A, in the order and as often as asked,
    with one trace per distinct song, ascending."""
    code = [0x8D, 0x10, 0x10, 0x8D, 0x18, 0xD4, 0x60]  # sta $1010: sta $d418: rts
    data = _code_psid(code, songs=3)
    trace = []
    got = transliterate.song_states(data, [2, 0, 2], trace=trace)
    assert [(s.label, s.memory[0x1010], s.io) for s in got] == [
        (k, k, ((0xD418, k, True),)) for k in (2, 0, 2)
    ]
    assert all(0x1010 in s.stored for s in got) and len(trace) == 2
    assert [s.label for s in transliterate.song_states(data)] == [0, 1, 2]
    assert transliterate.song_states(data, []) == []


def test_song_states_hold_the_bank_play_runs_in():
    """Whatever bank init leaves, a start state's $01 is the one the PSID driver sets around
    play, by play's address."""
    code = [0xA9, 0x35, 0x85, 0x01, 0x60]  # lda #$35: sta $01: rts
    for load, bank in ((0x1000, 0x37), (0xB000, 0x36)):
        (state,) = transliterate.song_states(_code_psid(code, load))
        assert state.memory[1] == bank


#: ldx #0: ldy #0: lda #4: sta $fb, then a wait of $fb * 65536 turns of dex: bne.
SLOW = "a200a000a90485fbcad0fd88d0fac6fbd0f6"


def test_init_runs_until_it_returns():
    """A start state and a reference are those of init's end, however long it takes; an init
    that never returns has none."""
    code = bytes.fromhex(SLOW + "a9558502" + "60" + "a5028d00d460")
    data = write_psid(load=0x1000, init=0x1000, play=0x1000 + len(code) - 6, image=code)
    (state,) = transliterate.song_states(data)
    assert state.memory[2] == 0x55
    assert sidtrace.reference(data, 1)[1] == [(0, 0x55)]
    stuck = write_psid(load=0x1000, init=0x1000, play=0x1003, image=b"\x4c\0\x10\x60")
    with pytest.raises(runfacts.Unproven, match="init does not return"):
        transliterate.song_states(stuck)


#: init: sta $a010: rts; play: lda $a010: sta $d418: rts, `more` before its rts.
UNDER_ROM = [0x8D, 0x10, 0xA0, 0x60, 0xAD, 0x10, 0xA0, 0x8D, 0x18, 0xD4]


def _rom_view(*more, first=()):
    """(PSID, play's start states, `rom_view`'s, its facts) of UNDER_ROM with `more`, `first`
    before play's load."""
    play = [*first, *UNDER_ROM[4:], *more, 0x60]
    image = bytes([*UNDER_ROM[:4], *play])
    data = write_psid(load=0x1000, init=0x1000, play=0x1004, image=image, songs=2)
    states = transliterate.song_states(data)
    scope = transliterate.play_scope(states, data, scope=runscope.Asked("calls", 2))
    facts = transliterate.play_facts(states, 0x1004, scope)
    return data, states, *transliterate.rom_view(states, 0x1004, scope, facts)


def _loads(data, states):
    """Each song's volume writes of the reference, and those its state's $a010 gives."""
    refs = [sidtrace.trace_psid(data, 1, song=k)[1] for k in range(len(states))]
    return refs, [[(24, s.memory[0xA010])] for s in states]


def test_play_reads_the_rom_over_the_data_init_leaves():
    """A byte play reads through a ROM window is the ROM's in the state it is lifted from, as
    the machine reads it, not the RAM's init stored below."""
    data, states, seen, _ = _rom_view()
    assert [s.memory[0xA010] for s in states] == [0, 1]
    refs, held = _loads(data, seen)
    assert refs == held


def _bank(value):
    """lda #value: sta $01."""
    return 0xA9, value, 0x85, 0x01


@pytest.mark.parametrize("value", [0x37, 0x36])
def test_play_that_banks_memory_reads_what_its_port_maps(value):
    """Play that sets $01 before its load reads the ROM where that maps it and the RAM init
    left where it does not, and is lifted from states holding what it reads."""
    data, states, seen, _ = _rom_view(*_bank(0x37), first=_bank(value))
    refs, held = _loads(data, seen)
    assert refs == held
    assert (seen is states) == (value == 0x36)


def test_code_below_a_rom_play_also_reads_stays():
    """A routine play banks in and runs keeps its bytes where play reads the same window's ROM
    elsewhere."""
    copy = [0xA9, 0x60, 0x8D, 0x00, 0xA1]  # lda #$60: sta $a100, in init
    play = [*UNDER_ROM[4:], *_bank(0x36), 0x20, 0x00, 0xA1, *_bank(0x37), 0x60]
    init = [*UNDER_ROM[:3], *copy, 0x60]
    at = 0x1000 + len(init)
    data = write_psid(
        load=0x1000, init=0x1000, play=at, image=bytes(init + play), songs=2
    )
    states = transliterate.song_states(data)
    scope = transliterate.play_scope(states, data, scope=runscope.Asked("calls", 2))
    facts = transliterate.play_facts(states, at, scope)
    seen, facts = transliterate.rom_view(states, at, scope, facts)
    refs, held = _loads(data, seen)
    assert refs == held != _loads(data, states)[1]
    assert seen[0].memory[0xA100] == 0x60 and 0xA100 in facts.executed


@pytest.mark.parametrize(
    "more",
    [
        (0x8D, 0x10, 0xA0),  # sta $a010
        (*_bank(0x36), 0xAD, 0x10, 0xA0, *_bank(0x37)),  # lda $a010 as RAM
    ],
)
def test_rom_read_over_ram_play_uses_is_refused(more):
    """One memory cannot hold both the ROM a byte is read from and the RAM it is stored to or
    also read from."""
    with pytest.raises(runfacts.Unproven):
        _rom_view(*more)


#: One play each: what it stores to $d400 is a register, a flag or the bank it is entered with.
ENTERED = {
    "X": "8e00d4a24060",  # stx $d400: ldx #$40: rts
    "Y": "8c00d4a04060",  # sty $d400: ldy #$40: rts
    "C": "a90169008d00d43860",  # lda #1: adc #0: sta $d400: sec: rts
    "PORT": "a5018d00d4a935850160",  # lda $01: sta $d400: lda #$35: sta $01: rts
}


def _entered(play, init="a219a00718"):
    """(data, start states, play's address, its scope and facts) of an init that by default
    leaves X = $19, Y = 7 and the carry clear."""
    code = bytes.fromhex(init + "60")
    data = write_psid(
        load=0x1000,
        init=0x1000,
        play=0x1000 + len(code),
        image=code + bytes.fromhex(play),
    )
    states = transliterate.song_states(data)
    scope = transliterate.play_scope(states, data, scope=runscope.Asked("calls", 3))
    at = 0x1000 + len(code)
    return data, states, at, scope, transliterate.play_facts(states, at, scope)


@pytest.mark.parametrize("held", ENTERED)
def test_every_call_is_entered_as_the_driver_enters_it(held):
    """The state the lift starts from sets what play reads of its entry state, and calling it
    from registers of 0 writes what the reference does, at every call."""
    data, states, play, scope, facts = _entered(ENTERED[held])
    name = transliterate.PORT if held == "PORT" else held
    assert name in transliterate.entry_reads(facts, states, play)[0]
    at, (state,), _ = transliterate.driven(states, data, (), scope, facts)
    assert at != play
    want = {"X": 0x19, "Y": 7, "C": 1, "PORT": 0x37}[held]
    assert sidtrace.reference(data, 3)[1:] == [[(0, want)]] * 3
    mpu, _ = wire_mpu(bytearray(state.memory))
    log = SidWriteLog(mpu, detail=False)
    for _ in range(3):
        mpu.x = mpu.y = 0
        log.start()
        mpu.run_to_rts(at, 0, 1000)
    assert log.calls == [[(0, want)]] * 3


@pytest.mark.parametrize(
    "play,init",
    [
        ("a2008e00d4e860", "a219"),  # ldx #0: stx $d400: inx: rts
        ("8e00d460", "a200"),  # stx $d400: rts, entered with X = 0
        ("18a90065028d00d460", "a200"),  # clc: adc with the driver's D, which is clear
    ],
)
def test_play_that_needs_no_entry_state_is_lifted_as_it_is(play, init):
    """Play that sets a register before it reads it, or is entered with the lift's own value
    of it at every call, keeps its entry, start states and facts."""
    data, states, at, scope, facts = _entered(play, init + "18")
    got = transliterate.driven(states, data, (), scope, facts)
    assert got == (at, states, facts) and got[1] is states and got[2] is facts


def test_the_entry_stub_leaves_plays_bytes_alone():
    """The stub follows the image, past any byte play takes or an index takes its accesses to,
    wherever the tune is loaded; play that takes its bytes only once it is entered through it
    is refused."""

    def entry(play):
        data, states, _, scope, facts = _entered(play)
        return transliterate.driven(states, data, (), scope, facts)[0]

    # stx $d400: lda operand: ldx #$40: rts, `lda` by its opcode
    play = "8e00d4{:02x}{:02x}{:02x}a24060".format
    end = 0x1000 + 6 + 9
    assert entry(play(0xAD, 0, 0)) == end
    assert entry(play(0xAD, end + 2 & 255, end >> 8)) == end + 3
    base = end - 0x18
    assert entry(play(0xBD, base & 255, base >> 8)) == base + 0x100
    # cpx #$19: bne past the load: stx $d400: rts, X another only as the driver enters it
    late = "e019d003ad{:02x}{:02x}8e00d460".format
    end = 0x1000 + 6 + 11
    with pytest.raises(runfacts.Unproven, match="bytes of its entry"):
        entry(late(end + 2 & 255, end >> 8))


def test_detail():
    """Detailed writes carry the storing instruction's pc and cycle from the call's start."""
    code = [0xA9, 0x01, 0x8D, 0x00, 0xD4, 0xEA, 0x8D, 0x01, 0xD4, 0x60]
    data = _code_psid(code)
    assert sidtrace.trace_psid(data, 1, detail=True)[1] == [
        (0, None, 0x1002, 1, 2),
        (1, None, 0x1006, 1, 8),
    ]
    assert sidtrace.trace_psid(data, 1)[1] == [(0, 1), (1, 1)]


def _overrun_code():
    """An indexed load, an indirect load and an indexed store leaving $1000-$10FF, then a
    plain read of the stored byte, each value written to the SID."""
    return [
        *(0xA2, 0x10),  # $1000 ldx #$10
        *(0xBD, 0xF8, 0x10),  # $1002 lda $10f8,x ($1108)
        *(0x8D, 0x00, 0xD4),  # $1005 sta $d400
        *(0xA0, 0x05),  # $1008 ldy #5
        *(0xB1, 0xFB),  # $100a lda ($fb),y ($2005)
        *(0x8D, 0x01, 0xD4),  # $100c sta $d401
        *(0xA9, 0x33),  # $100f lda #$33
        *(0x9D, 0xF8, 0x10),  # $1011 sta $10f8,x ($1108)
        *(0xAD, 0x08, 0x11),  # $1014 lda $1108
        *(0x8D, 0x02, 0xD4),  # $1017 sta $d402
        0x60,
    ]


def test_overrun_remap():
    """Under the overrun rule a site's accesses outside its object read 0 and write nothing;
    its pointer bytes, other instructions and accesses inside the object are the machine's.
    """
    data = _code_psid(_overrun_code())
    poke = {0x1108: 0x77, 0x2005: 0x66, 0xFB: 0x00, 0xFC: 0x20}
    obj = [[0x1000, 0x10FF]]
    sites = [
        {"pc": 0x1002, "ok": obj, "addr": [0x10F8, 0x11F7]},
        {"pc": 0x100A, "ok": obj, "addr": [0x0000, 0xFFFF]},
        {"pc": 0x1011, "ok": obj, "addr": [0x10F8, 0x11F7]},
    ]

    def run(s):
        return sidtrace.trace_psid(data, 0, poke=poke, remap=sidtrace.overrun_remap(s))

    assert run(()) == [[(0, 0x77), (1, 0x66), (2, 0x33)]]
    assert run(sites) == [[(0, 0), (1, 0), (2, 0x77)]]
    inside = [{**s, "ok": [[0x0000, 0xFFFF]]} for s in sites]
    assert run(inside) == run(())


def test_overrun_remap_last():
    """A site with `last` reads the byte there instead of 0 outside its object."""
    data = _code_psid(_overrun_code())
    poke = {0x1108: 0x77, 0x10FF: 0x55, 0x2005: 0x66, 0xFB: 0x00, 0xFC: 0x20}
    obj = [[0x1000, 0x10FF]]
    sites = [
        {"pc": 0x1002, "ok": obj, "addr": [0x10F8, 0x11F7], "last": 0x10FF},
        {"pc": 0x100A, "ok": obj, "addr": [0x0000, 0xFFFF]},
    ]
    got = sidtrace.trace_psid(data, 0, poke=poke, remap=sidtrace.overrun_remap(sites))
    assert got == [[(0, 0x55), (1, 0), (2, 0x33)]]


def test_overrun_remap_indexed_pointer():
    """A (zp,X) site reads its pointer bytes at operand + X as they are, then the access
    outside its object its `last` byte."""
    code = [0xA2, 0x02, 0xA1, 0xFB, 0x8D, 0x00, 0xD4, 0x60]  # ldx #2: lda ($fb,x): sta
    poke = {0xFD: 0x00, 0xFE: 0x30, 0x3000: 0x42, 0x3001: 0x24, 0x2000: 0x99}
    site = {"pc": 0x1002, "addr": [0x0000, 0xCFFF], "ok": [[0x3000, 0x3000]]}
    data = _code_psid(code)
    for ok, want in (([[0x3000, 0x3000]], 0x42), ([[0x3001, 0x3001]], 0x99)):
        remap = sidtrace.overrun_remap([{**site, "ok": ok, "last": 0x2000}])
        assert sidtrace.trace_psid(data, 0, poke=poke, remap=remap) == [[(0, want)]]


def test_effects(tmp_path):
    """A site takes effect where the original accesses outside its object: from init, once
    per call, at the addresses it took; it is a lift error only where those are
    bytes of its own data block, not another block past state, and every effect counts where
    the lift gives none."""
    data = _code_psid(_overrun_code())
    obj = [[0x1000, 0x10FF]]
    sites = [
        {"pc": 0x1002, "ok": obj, "addr": [0x10F8, 0x11F7]},
        {"pc": 0x1011, "ok": [[0x1100, 0x11FF]], "addr": [0x10F8, 0x11F7]},
    ]
    found = sidtrace.effects(data, 2, sites)
    assert list(found) == [0x1002] and found[0x1002][:2] == (0, 3)
    assert list(np.flatnonzero(found[0x1002][2])) == [0x1108]
    song = tmp_path / "song.json"
    song.write_text("[[4096, 4607]]", encoding="utf-8")
    lost = sidtrace.hidden(sites, found, sidtrace.read_song_data(str(song)))
    assert [(s["pc"], list(a)) for s, _, _, a in lost] == [(0x1002, [0x1108])]
    song.write_text("[[8192, 8447]]", encoding="utf-8")
    assert not sidtrace.hidden(sites, found, sidtrace.read_song_data(str(song)))
    song.write_text("[[4096, 4351], [4353, 4607]]", encoding="utf-8")
    beyond = sidtrace.read_song_data(str(song))
    assert not sidtrace.hidden(sites, found, beyond)
    assert list(np.flatnonzero(sidtrace.own_block(sites[0], beyond))) == list(
        range(4096, 4352)
    )
    song.write_text("null", encoding="utf-8")
    assert sidtrace.read_song_data(str(song)) is None
    assert len(sidtrace.hidden(sites, found, None)) == 1
    assert sidtrace.read_song_data(None) is None


def test_effects_separate_sites():
    """An indexed read and store to the same byte count separately from the plain read."""
    data = _code_psid(_overrun_code())
    sites = [
        {"pc": p, "ok": [[0x1000, 0x10FF]], "addr": [0x10F8, 0x11F7]}
        for p in (0x1011, 0x1002)
    ]
    found = sidtrace.effects(data, 2, sites)
    assert list(found) == [0x1002, 0x1011]
    for first, count, mask in found.values():
        assert (first, count) == (0, 3)
        assert np.flatnonzero(mask).tolist() == [0x1108]
    pointer = {"pc": 0x100A, "ok": [], "addr": [0xFB, 0xFC]}
    assert not sidtrace.effects(data, 2, [pointer])


def test_overrun_sources():
    """Outside its runs a site reads 0, or its `last` address, or the last record of the
    nearest run below, repeated; its runs and I/O read as they stand."""
    site = {
        "pc": 1,
        "addr": [0x2000, 0x2020],
        "ok": [[0x2000, 0x2005], [0x2010, 0x2013]],
    }
    zero = sidtrace.overrun_sources(site)
    assert zero[0x2006] == -2 and zero[0x2003] == zero[0x2021] == -1
    clamp = sidtrace.overrun_sources({**site, "last": [[0x2004, 2], [0x2013, 1]]})
    got = [int(clamp[a]) for a in (0x2006, 0x2007, 0x200F, 0x2014, 0x2020)]
    assert got == [0x2004, 0x2005, 0x2005, 0x2013, 0x2013]
    assert (
        sidtrace.overrun_sources({**site, "last": 0x2002})[0x2006:0x2010] == 0x2002
    ).all()
    io = {"pc": 1, "addr": [0xCFFF, 0xD001], "ok": []}
    assert sidtrace.overrun_sources(io)[0xCFFF] == -2
    assert sidtrace.overrun_sources(io)[0xD000] == -1
    assert sidtrace.overrun_zeros(io)[0xD000] == -2


CAPTURES = pathlib.Path("/scratch/datasets/hvsc/C64Music")


@pytest.mark.skipif(not CAPTURES.exists(), reason="no HVSC captures")
@pytest.mark.local_library
def test_against():
    """The original renders as its capture."""
    fixtures = pathlib.Path(__file__).resolve().parents[1] / "fixtures"
    data = (fixtures / "Emomyst.sid").read_bytes()
    path = hvsc_capture(data, 0, fixtures, CAPTURES)
    assert path is not None and sidtrace.against(path, data, 1) is None


def test_boot_ram():
    """Init starts on pysidtracker's PSID RAM: the driver's clear, the BASIC LOAD
    pointers, the PAL flag, $D418 and init's bank; play runs in play's bank."""
    data = _code_psid([0x60], load=0xC000)
    ram = sidtrace.boot_ram(data)
    assert ram[0x2D:0x2F] == ram[0xAE:0xB0] == bytes([0x01, 0xC0])
    assert ram[0xAC:0xAE] == bytes([0x00, 0xC0])
    assert (ram[1], ram[0x2A6], ram[0xD418], ram[0x200]) == (0x36, 1, 0x0F, 0)
    mpu, _, play = sidtrace.boot(data)
    assert (mpu.memory[1], play) == (0x36, 0xC000)


def test_sid_model():
    """The header names the SID model both sides of a comparison play on; a model given
    overrides it."""
    data = _code_psid(OSC3, flags=0x20)
    assert sidtrace.header_model(data) == "8580"
    assert sidtrace.header_model(_code_psid(OSC3)) == "6581"
    ref = sidtrace.trace_psid(data, 0)
    assert ref == sidtrace.trace_psid(data, 0, sid_model="8580")
    assert ref != sidtrace.trace_psid(data, 0, sid_model="6581")


def test_patched():
    """Patches address the image by load address, whatever the header's size."""
    for embed in (False, True):
        data = sidtrace.patched(_code_psid([1, 2, 3], embed_load=embed), {0x1001: 9})
        assert sidtrace.psid_parts(data)[3] == bytes([1, 9, 3])


def test_orbit_spans():
    """The state an orbit hashes is every byte outside the volatile spans, which it keeps
    apart."""
    keep, vol = sidtrace.orbit_spans([(0xD000, 0xE000), (0x10, 0x12)])
    assert keep == [range(0, 0x10), range(0x12, 0xD000), range(0xE000, 0x10000)]
    assert vol == [range(0x10, 0x12), range(0xD000, 0xE000)]
    assert sidtrace.orbit_spans(()) == ([range(0, 0x10000)], [])
