"""A tune of several players at one address: each is lifted apart, and every song plays."""

import json
import random

import pytest
from jennings.acme import assemble

from sidlifter import (
    eventlog,
    fuzzplayer,
    hvsc_batch,
    hvsc_discovery as survey,
    hvsc_replay,
    liftcheck,
    runscope,
    sidtrace,
    stages,
    transliterate,
)

#: Init copies the player of the song in A to $C000: song 1 the second, any other the first.
COPY = """
init:   LDX #0
        STX $C100
        CMP #1
        BEQ other
-       LDA first,X
        STA $C000,X
        INX
        CPX #first_end-first
        BNE -
        RTS
other:
-       LDA second,X
        STA $C000,X
        INX
        CPX #second_end-second
        BNE -
        RTS
play = $C000
first:  !pseudopc $C000 {
        INC $C100
        INC at+1
at:     LDA #$10
        STA $D400
        LDX $C100
        TXA
        EOR #$FF
        STA $D401
        LDA #$21
        STA $D404
        RTS
}
first_end:
second: !pseudopc $C000 {
        DEC $C100
        LDY $C100
        TYA
        AND #7
        TAY
        LDA notes,Y
        STA $D408
        LDX at2+1
        INX
        TXA
        AND #7
        STA at2+1
at2:    LDY #0
        LDA notes,Y
        STA $D407
        RTS
notes:  !byte 3,1,4,1,5,9,2,6
}
second_end:
"""
#: Init sets one instruction of the player: song 1 leaves it as it is.
PATCH = """
init:   CMP #1
        BEQ +
        LDA #$69
        STA op
+       RTS
play:   LDA $C100
        CLC
op:     SBC #3
        STA $C100
        STA $D400
        RTS
"""
CALLS = 20


def tune(body, songs=3):
    """The PSID of `body`, its header declaring `songs`."""
    data = bytearray(assemble(fuzzplayer.HEADER + body + "\n}\n")[0])
    data[14:16] = songs.to_bytes(2, "big")
    return bytes(data)


@pytest.fixture(name="two", scope="module")
def two_players():
    """A tune whose songs 0 and 2 are of one player and song 1 of another."""
    return tune(COPY)


def test_songs_of_one_player():
    """Most of what the shorter song runs is the other's, or a third song's joins them,
    whatever the order; code that shares its place alone does not."""
    main = {pc << 8 | 0xA9 for pc in range(100)}
    patched = main - {5 << 8 | 0xA9} | {5 << 8 | 0x60}
    effect = {pc << 8 | 0xA9 for pc in range(60, 120)}
    other = {pc << 8 | 0x8D for pc in range(100)}
    dispatched = {pc << 8 | 0xA9 for pc in [0, 1, *range(200, 260)]}
    late = {pc << 8 | 0xA9 for pc in range(90, 130)}
    ran = [main, other, patched, dispatched, effect, late]
    assert transliterate.players(ran) == [[0, 2, 4, 5], [1], [3]]
    assert transliterate.players([main, late]) == [[0], [1]]
    order = list(range(len(ran)))
    for seed in range(5):
        random.Random(seed).shuffle(order)
        got = transliterate.players([ran[i] for i in order])
        assert {frozenset(order[i] for i in songs) for songs in got} == {
            frozenset({0, 2, 4, 5}),
            frozenset({1}),
            frozenset({3}),
        }


def test_each_player_is_lifted_apart(tmp_path, two):
    """Every song plays from the C of its player, which holds none of the other's."""
    scope = runscope.Asked(calls=CALLS)
    made = list(transliterate.lifts(two, "gen.h", scope=scope))
    assert [list(info["headers"]) for _, _, info in made] == [[0, 2], [1]]
    assert all(info["players"] == [[0, 2], [1]] for _, _, info in made)
    assert [info["scope"]["calls"] for _, _, info in made] == [[CALLS] * 2, [CALLS]]
    c, h, info = transliterate.transliterate(two, "gen.h", scope=scope, song=1)
    assert (c, h) == made[1][:2] and h == info["headers"][1]
    for c, _, info in made:
        for song, h in info["headers"].items():
            prg = transliterate.compile_prg(
                transliterate.write(tmp_path, c, h, "gen.h")
            )
            assert sidtrace.compare(two, str(prg), CALLS, song)[2] is None


def test_a_patched_player_is_one(tmp_path):
    """An instruction init sets by the song leaves one player: one C for every song."""
    psid = tune(PATCH, 2)
    made = list(transliterate.lifts(psid, "gen.h", scope=runscope.Asked(calls=CALLS)))
    assert len(made) == 1
    c, _, info = made[0]
    assert "players" not in info
    for song, h in info["headers"].items():
        prg = transliterate.compile_prg(transliterate.write(tmp_path, c, h, "gen.h"))
        assert sidtrace.compare(psid, str(prg), CALLS, song)[2] is None


def test_song_builds(tmp_path, two):
    """The songs of the other player are listed, with what their comparison takes."""
    sid = tmp_path / "t.sid"
    sid.write_bytes(two)
    args = [sid, tmp_path / "gen", "--header", "t.h", "--song-builds", tmp_path]
    args += ["--overruns", tmp_path / "gen/overruns.json", "--calls", CALLS]
    assert transliterate.main([str(a) for a in [*args, "--no-reading"]]) == 0
    assert (tmp_path / "songs").read_text("utf-8").split() == ["2", "1"]
    assert (tmp_path / "players").read_text("utf-8").split() == ["1"]
    text = [(tmp_path / d / "t_play.c").read_text("utf-8") for d in GENS]
    assert text[0] == text[1] != text[2]
    prgs = [
        transliterate.compile_prg(
            [*map(str, (tmp_path / d / "units").read_text("utf-8").split())]
        )
        for d in GENS[1:]
    ]
    site = {"pc": 0xC000, "addr": [0, 1], "ok": [[0, 1]]}
    (tmp_path / "gen/overruns.json").write_text(json.dumps([site]), "utf-8")
    trace = [sid, prgs[0], "--songs", "2-3", "--frames", CALLS]
    trace += ["--song-prg", 1, prgs[1], "--song-lift", 1, tmp_path / GENS[2]]
    assert sidtrace.main([str(a) for a in trace]) == 0


#: The directories of the start song's units, of song 2's and of song 1's.
GENS = ("gen", "song2/gen", "song1/gen")


def test_batch_replays_every_player(tmp_path, two):
    """A corpus lift keeps each player's C, and its replay plays every song's calls."""
    sid = tmp_path / "two.sid"
    sid.write_bytes(two)
    key, row = survey.catalog(tmp_path, [(sid, ["x"])])["files"].popitem()
    out = tmp_path / "out" / key
    scope = runscope.Asked(calls=(7, 5, 6))
    row.update(hvsc_batch.measure(tmp_path, out, row, scope))
    assert row["scope"]["calls"] == [7, 6, 5]
    got = hvsc_replay.replay(tmp_path, out, row, 100)
    assert got["outcome"] == hvsc_replay.OK
    assert [(s["song"], s["calls"]) for s in got["songs"]] == [(0, 7), (2, 6), (1, 5)]
    source = out / "song1" / stages.C
    source.write_text(source.read_text("utf-8").replace("= v;", "= v ^ 1;"), "utf-8")
    assert hvsc_replay.replay(tmp_path, out, row, 100)["outcome"] == "writes differ"


def test_events_of_another_players_song(two):
    """A song's reads are logged in the C of its own player."""
    _, summary, _, _ = eventlog.run_tune(two, CALLS, song=1)
    assert summary["sid_writes"] == 2 * CALLS


def test_liftcheck_walks_the_songs_lifted(tmp_path, two):
    """The orbits checked are of the songs of the player lifted."""
    liftcheck.lift(two, tmp_path)
    assert json.loads((tmp_path / "bounds.json").read_text("utf-8"))["songs"] == [0, 2]
    assert liftcheck.check_orbit(tmp_path, two, CALLS).startswith("OK")
