"""Tunes without a play address, lifted as calls of the player their interrupts run."""

import json
from dataclasses import replace

import pytest
from awhbitahl.runfacts import Unproven
from jennings_handler import player
from pypsid import write_psid

import hvsc_batch
import hvsc_discovery as survey
import hvsc_replay
import interrupt_play
import runscope
import sidtrace
import transliterate

#: Install a CINV handler and return with interrupts on.
INSTALL = "78 a9408d1403 a9108d1503 {setup} 58 60"
#: Call the player at $1080, acknowledge the timer and leave through the KERNAL.
HANDLER = "208010 ad0ddc 4c81ea"
#: Add song and carry-free step to a counter and write it.
PLAY = "18 ad0011 6901 8d0011 8d00d4 60"


def tune(play=PLAY, handler=HANDLER, setup="", songs=1):
    """An RSID with its init at $1000, handler at $1040 and player at $1080."""
    parts = (bytes.fromhex(x) for x in (INSTALL.format(setup=setup), handler, play))
    return write_psid(
        load=0x1000,
        init=0x1000,
        play=0,
        image=b"".join(p.ljust(64, b"\xea") for p in parts),
        name="irq",
        kind="RSID",
        embed_load=True,
        songs=songs,
    )


@pytest.mark.parametrize("songs", [1, 2])
def test_the_player_is_lifted_and_replays(tmp_path, songs):
    """Init keeps the song in the counter, so each song starts elsewhere."""
    raw = tune(setup="8d0011", songs=songs)
    sid = tmp_path / "irq.sid"
    sid.write_bytes(raw)
    key, row = survey.catalog(tmp_path, [(sid, ["x"])], True)["files"].popitem()
    out = tmp_path / "out" / key
    calls = (6, 4)[:songs]
    row.update(hvsc_batch.measure(tmp_path, out, row, runscope.Asked(calls=calls)))
    assert "failure" not in row and not row["interrupt"]
    assert row["scope"]["calls"] == list(calls) and row["unbounded"] == 0
    got = hvsc_replay.replay(tmp_path, out, row, 100)
    assert got["outcome"] == hvsc_replay.OK
    assert [s["calls"] for s in got["songs"]] == list(calls)
    first, second = sidtrace.reference(raw, 2, song=songs - 1)[1:]
    assert second[0][1] == first[0][1] + 1


def test_data_far_from_the_code_is_lifted(tmp_path):
    """The player reads through a pointer into a page init fills away from the program."""
    fill = "a200 8a 9d0030 e8 d0f9 a900 85fb a930 85fc"
    raw = tune(play="ac0011 c8 8c0011 b1fb 8d00d4 60", setup=fill)
    sid = tmp_path / "irq.sid"
    sid.write_bytes(raw)
    key, row = survey.catalog(tmp_path, [(sid, ["x"])], True)["files"].popitem()
    out = tmp_path / "out" / key
    row.update(hvsc_batch.measure(tmp_path, out, row, runscope.Asked(calls=300)))
    assert not row["interrupt"] and row["unbounded"] == 0
    assert hvsc_replay.replay(tmp_path, out, row, 300)["outcome"] == hvsc_replay.OK


def test_a_setup_write_to_a_read_only_register_is_no_state():
    """Init clears the paddle register with the volume."""
    raw = tune(setup="a900 8d18d4 8d19d4 a90f 8d18d4")
    ((_, got),) = interrupt_play.players(raw).items()
    assert 0xD419 in dict(got.sid)
    assert [a for a, *_ in interrupt_play.states({0: got})[0].io] == [0xD418]
    assert sidtrace.reference(raw, 1)[0] == [(0x18, 0x0F)]


def test_a_player_called_too_seldom_is_refused(monkeypatch):
    """The machine reaches fewer calls than the scope in the time they may take."""
    raw = tune()
    got = interrupt_play.players(raw)
    held = runscope.Held(runscope.CALLS, (300,), "given")
    few = replace(got[0], calls=299, writes=got[0].writes[:299])
    monkeypatch.setattr(interrupt_play, "found", lambda *_: few)
    with pytest.raises(Unproven, match="299 of 300 calls"):
        interrupt_play.check(raw, got, held)


def test_a_length_is_taken_at_the_players_period(monkeypatch):
    """Ten seconds hold the calls the timer makes in them."""
    raw = tune()
    got = interrupt_play.players(raw)
    held = runscope.Held(runscope.LENGTH, (500,), "listed")
    monkeypatch.setattr(runscope, "held", lambda asked, _: held)
    monkeypatch.setattr(interrupt_play, "calls_per_second", lambda *_: 50)
    ((calls),) = interrupt_play.scope(raw, got, None).calls
    assert calls == pytest.approx(500 / 50 * 985248 / got[0].period, abs=1)


@pytest.mark.parametrize(
    "raw",
    [
        tune(play="60"),
        tune(play="ad0011 49c0 8d0011 8d00d4 ad0ddc 60", handler="208010 4c81ea"),
    ],
    ids=["none", "reads a device"],
)
def test_other_tunes_keep_the_interrupt_route(raw):
    """A silent tune has no player, and the certifier refuses one that loads a device."""
    _, _, info = transliterate.transliterate(raw, "t.h", scope=runscope.Asked(calls=3))
    assert "cycles" in info


def test_a_rule_that_changes_the_player_is_refused(monkeypatch):
    """A lift whose overrun rule changes what is played gives way to the interrupt route."""
    raw = tune()
    got = interrupt_play.players(raw)
    held = runscope.Held(runscope.CALLS, (5,), "given")
    assert interrupt_play.same(raw, got, held, None)
    site = {"pc": 0x1081, "ok": [[0x1101, 0x1102]], "addr": [0x1100, 0x1102]}
    assert not interrupt_play.same(raw, got, held, sidtrace.overrun_remap([site]))
    monkeypatch.setattr(interrupt_play, "same", lambda *_: False)
    _, _, info = transliterate.transliterate(raw, "t.h", scope=runscope.Asked(calls=3))
    assert "cycles" in info


def test_a_player_that_stops_being_the_machines_is_refused(monkeypatch):
    """The player is compared over the whole scope, not the calls that find it."""
    raw = tune()
    got = interrupt_play.players(raw)
    held = runscope.Held(runscope.CALLS, (5,), "given")
    interrupt_play.check(raw, got, held)
    monkeypatch.setattr(
        interrupt_play, "found", lambda *_: player.Player("foreground", calls=5)
    )
    with pytest.raises(Unproven, match="foreground within 5 calls"):
        interrupt_play.check(raw, got, held)
    with pytest.raises(ValueError, match="foreground after 5 of 9 calls"):
        interrupt_play.trace(raw, 9, 0)


def test_a_rule_that_changes_the_original_is_no_match(tmp_path, monkeypatch):
    """The lift agrees with the original under its overrun rule, the original does not."""
    (tmp_path / "lift.c").write_text("")
    (tmp_path / "info.json").write_text(
        json.dumps({"headers": {"0": ""}, "overruns": [1]})
    )
    monkeypatch.setattr(hvsc_replay.c64run, "build", lambda *_: {"prg": "x"})
    monkeypatch.setattr(sidtrace, "compare", lambda *_: (2, 2, None))
    plain, ruled = [[], [(0, 1)], [(0, 2)]], [[], [(0, 1)], [(0, 3)]]
    monkeypatch.setattr(
        sidtrace,
        "reference",
        lambda psid, n, sites=(), song=0: ruled if sites else plain,
    )
    got = hvsc_replay.play(tmp_path, tune(), [2])
    assert got["songs"] == [
        {"song": 0, "outcome": hvsc_replay.RULE, "call": 2, "writes": 2}
    ]
