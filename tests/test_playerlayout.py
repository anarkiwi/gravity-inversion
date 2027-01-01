"""The names a tune's tracker gives its data (``sidlifter/playerlayout.py``)."""

import json
from types import SimpleNamespace

from pygoattracker import gt1, gt1spec
import pytest

from sidlifter import (
    playerlayout,
    runscope,
    tabletruth,
    transliterate,
)


def _psid(tune):
    return (tabletruth.ROOT / tabletruth.load(tune)["psid"]).read_bytes()


def _named(tune):
    return {t.name: t for t in playerlayout.layout(_psid(tune)) or ()}


@pytest.mark.parametrize(
    "tune, field, stride, half, leads",
    [
        ("automatas", "freq_lo", 49, "pat_lo", "pattern"),
        ("incoherent", "chnfreq_lo", 7, "patttbl_lo", "patterns"),
        ("emomyst", "freq_lo", 7, "pptr_lo", "patterns"),
    ],
)
@pytest.mark.local_library
def test_a_known_tracker_names_its_tables(tune, field, stride, half, leads):
    """Each table is where the tune's truth has it, a voice's variable an element a voice, a
    pointer table's halves a pair that leads to what the pointers are of."""
    named = _named(tune)
    assert (named[field].length, named[field].stride) == (3, stride)
    high = named[half.replace("_lo", "_hi")]
    assert named[half].points == high.points == leads
    truth = json.loads(tabletruth.truth_path(tune).read_text(encoding="utf-8"))
    pointers = next(
        r
        for r in truth["regions"]
        if r["kind"] == "addr_table" and r["addr"] == named[half].address
    )
    assert (pointers["hi"], pointers["count"]) == (high.address, high.length)


@pytest.mark.local_library
def test_two_bytes_a_player_combines_are_no_word():
    """defMON's ``wgh`` and ``wgl`` are two waveform bytes, GoatTracker's ``lo`` and ``hi`` a
    word's."""
    assert {"wgh", "wgl"} <= _named("automatas").keys()
    assert "chnfreqlo" not in _named("incoherent")


@pytest.mark.local_library
def test_goattrackers_commands_are_an_enumeration():
    """The commands' variables hold them and the jump tables are indexed by them."""
    named = _named("incoherent")
    command = named["chnfx"].values
    assert command.values[3] == "CMD_TONEPORTA"
    assert named["tick0jumptbl"].index is command is named["chnnewfx"].values


@pytest.mark.parametrize("family", list(gt1spec.OPERANDS))
@pytest.mark.local_library
def test_goattracker_1_names_its_song_player_and_operands(monkeypatch, family):
    """An instrument is a record of the packed row's bytes, the tables follow in the packed
    order, and an operand the player modifies has its name."""
    song = gt1.Gt1Song(
        next(n for n, facts in gt1.PLAYERS.items() if facts["family"] == family),
        0x1000,
        instruments=[gt1.Gt1Instrument()] * 2,
        wavetable=[(0, 0)] * 3,
        orderlists=[[b"\xff"] * 3],
        patterns=[b"\xff"] * 4,
    )
    operands = gt1spec.OPERANDS[family]
    places = {name: 0x900 + i for i, name in enumerate(operands)}
    monkeypatch.setattr(gt1, "decompile_gt1", lambda _: song)
    monkeypatch.setattr(gt1spec, "locate", lambda *_: None)
    monkeypatch.setattr(gt1spec, "layout", lambda *_: places)
    fmt = SimpleNamespace(name="goattracker1")
    monkeypatch.setattr(playerlayout, "find_format", lambda _: fmt)
    got = _named("automatas")
    start = song.address + song.ref.length
    assert (got["ins_wave_ptr"].address, got["ins_wave_ptr"].stride) == (start + 7, 8)
    assert got["wavetbl"].address == start + 16 and got["wavetbl"].length == 3
    assert got["notetbl"].address == start + 19
    songs = got["songtbl_lo"]
    assert (songs.address, songs.length, songs.points) == (start + 22, 3, "songs")
    assert got["songtbl_hi"].address == start + 25 and got["patttbl_hi"].length == 4
    assert got["chnnote"].stride == 7 and got["fxjmp"].address == places["fxjmp"]


@pytest.mark.local_library
def test_a_part_the_player_lacks_loses_its_names_alone(monkeypatch, capsys):
    """A reader that fails leaves the other parts' names; a tune no reader knows has none."""

    def broken(_):
        raise KeyError("freqtbh")

    whole = _named("emomyst")
    monkeypatch.setattr(playerlayout.tablesources, "sw_song", broken)
    less = _named("emomyst")
    assert "pptr_lo" in whole and "pptr_lo" not in less
    assert less["seqpos"] == whole["seqpos"]
    assert "a part has no names" in capsys.readouterr().err
    assert playerlayout.layout(_psid("ghouls")) is None


@pytest.mark.local_library
def test_a_lift_goes_by_its_trackers_names():
    """The lift of a defMON tune calls its voices' variables and its patterns by name."""
    c, h, info = transliterate.transliterate(_psid("automatas"), "gen.h")
    assert "uint8_t freq_lo[3]" in h and "freq_lo[" in c
    assert "data_at(pattern, " in c and "word(ptr, " in c
    used = set(info["layout"]["storage"].values()) | set(info["layout"]["views"])
    assert {"column1", "trigger", "note_base", "rows_lo"} <= used


@pytest.mark.local_library
@pytest.mark.parametrize("packed", [False, True])
def test_goattracker_names_reach_the_lift(packed):
    """Use the player's frequency lanes and pointer tables in executable C."""
    psid = _psid("incoherent")
    options = {} if packed else {"scope": runscope.Asked(calls=256), "synthetic": False}
    code, _, info = transliterate.transliterate(psid, "gen.h", **options)
    storage = set(info["layout"]["storage"].values())
    lanes = set(info["layout"]["views"]) if packed else storage
    assert {"chnfreq_lo", "chnfreq_hi"} <= lanes
    assert {"patttbl_lo", "patttbl_hi"} <= storage
    assert "word(patttbl, " in code
    if packed:
        assert "uint16_t chnfreq = word(chnfreq, voice_offset)" in code
    row = "voice_offset" if packed else "record_index"
    for reg, table in (("PW", "chnpulse"), ("FREQ", "chnfreq")):
        helper = f"write_sid_v_{reg.lower()}_from_state_lo_hi"
        assert f"{helper}(voice, {row});" in code
        low, high = (
            f"io_write(SID_V_{reg}_{half}(voice), {table}_{half.lower()}[{row}]);"
            for half in ("LO", "HI")
        )
        assert code.index(low) < code.index(high)
