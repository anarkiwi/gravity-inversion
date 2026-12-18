"""Tests for tools/reduce.py and tools/reducepasses.py on a synthetic three-voice sequencer:
two songs, a tempo counter reloaded from an immediate, per-voice counters reloaded from a
duration table, per-voice sequence starts and end-marked sequences."""

import dataclasses
import json
import sys
from dataclasses import replace

import numpy as np
import pytest
from jennings.acme import assemble

import fuzzplayer
import reduce
import reducepasses

PLAYER = """
init:
    tax
    lda offs,x
    sta off
    ldx #2
-   lda #0
    sta pos,x
    lda #1
    sta ctr,x
    dex
    bpl -
    lda #1
    sta tick
    rts
play:
    dec tick
    bne done
tempo lda #4
    sta tick
    ldx #2
voice dec ctr,x
    bne next
again lda start,x
    clc
    adc off
    adc pos,x
    tay
fetch lda seq,y
    cmp #$ff
    bne note
    lda #0
    sta pos,x
    beq again
note sta $d400,x
    lda dur,y
    sta ctr,x
    inc pos,x
next dex
    bpl voice
done rts
dead lda #7
    sta $d418
    rts
offs !byte 0, s3 - seq
start !byte 0, s1 - seq, s2 - seq
seq !byte $30, $31, $32, $33, $34, $ff
s1 !byte $40, $41, $42, $43, $44, $45, $46, $ff
s2 !byte $50, $51, $52, $ff
s3 !byte $60, $61, $62, $63, $64, $65, $66, $67, $68, $69, $6a, $ff
    !byte $70, $71, $72, $73, $74, $75, $76, $ff
    !byte $78, $79, $7a, $ff
dur !fill 40, 3
unused !byte 1, 2, 3, 4
off !byte 0
tick !byte 0
pos !byte 0, 0, 0
ctr !byte 0, 0, 0
pad !fill 6, 9
"""

CAPS = reduce.Caps(calls=4096, max_cycles=5000)
#: A test command that passes while the file holds the byte pair given as two arguments.
HOLDS = (
    f'{sys.executable} -c "import sys; a, b, p = sys.argv[1:]; '
    "sys.exit(bytes([int(a), int(b)]) not in open(p, 'rb').read())\""
)
#: A test command that passes on two songs, or one whose image ends with a song stub.
STUBBED = (
    f"{sys.executable} -c \"import sys; d = open(sys.argv[1], 'rb').read(); "
    'sys.exit(not (d[15] == 2 or d[-5] == 0xA9))"'
)
#: A test command that prints the candidate's size as its metric and always passes.
SIZED = (
    f"{sys.executable} -c "
    "\"import os, sys; print('reduce-cost:', os.path.getsize(sys.argv[1]))\""
)


def player():
    """(PSID, symbols) of the synthetic player with two songs."""
    return assemble(
        fuzzplayer.HEADER.replace("!be16 1,1", "!be16 2,1") + PLAYER + "\n}\n"
    )


@pytest.fixture(scope="module", name="built")
def fixture_built():
    """(tune, symbols) of the synthetic player."""
    psid, syms = player()
    return reduce.Tune.parse(psid), syms


def reducer(tune, tmp_path, command="true", **kw):
    """A :class:`reduce.Reducer` of `tune` under test `command`."""
    return reduce.Reducer(tune, reduce.Test(command, tmp_path / "work"), CAPS, **kw)


def test_measure_counts_the_orbit_and_the_bytes_play_touches(built):
    """Measure counts the orbit and the bytes play touches."""
    tune, syms = built
    run = reduce.measure(tune, CAPS)
    assert run.closed and len(run.states) == 2
    one = reduce.measure(replace(tune, head=tune.head.replace(songs=1)), CAPS)
    assert 0 < one.calls < run.calls
    assert run.code[syms["play"]] and not run.code[syms["dead"]]
    assert run.loads[syms["seq"]] and not run.loads[syms["unused"]]
    assert run.stores[syms["tick"]] and run.init_stores[syms["off"]]
    assert run.init[syms["offs"]] and not run.touched[syms["offs"]]
    loads = run.site_loads()
    assert loads[syms["again"]].tolist() == list(
        range(syms["start"], syms["start"] + 3)
    )
    c = reduce.cost(tune, run)
    assert c.touched == int((run.touched & tune.span()).sum()) and c.size == len(
        tune.image
    )


def test_measure_rejects_a_call_that_does_not_return(built):
    """Measure rejects a call that does not return."""
    tune, syms = built
    stuck = tune.poke([(syms["seq"], 0xFF), (syms["s3"], 0xFF)])
    assert reduce.measure(stuck, CAPS) is None
    run = reduce.measure(tune, CAPS)
    assert run is not None
    assert reduce.measure(tune, dataclasses.replace(CAPS, mean_cycles=20)) is None
    assert reduce.measure(tune, dataclasses.replace(CAPS, calls=32)).calls == 2 * 33


def test_a_reduction_under_a_test_that_always_passes_is_minimal(built, tmp_path):
    """A reduction under a test that always passes is minimal."""
    tune, syms = built
    r = reducer(tune, tmp_path)
    out = r.reduce(reducepasses.DEFAULT)
    assert r.cost < r.first and r.run.closed
    assert out.head.songs == 1
    assert r.cost.calls <= 8
    assert len(out.image) < len(tune.image)
    assert {s["pass"] for s in r.accepted} >= {
        "one_song",
        "inert",
        "sequences",
        "counters",
    }
    costs = [tuple(s["cost"]) for s in r.accepted]
    assert costs == sorted(costs, reverse=True) and len(set(costs)) == len(costs)
    assert out.image[syms["tempo"] + 1 - tune.load] == 1


def test_the_test_keeps_what_it_asks_for(built, tmp_path):
    """The test keeps what it asks for."""
    tune, syms = built
    r = reducer(tune, tmp_path, f"{HOLDS} {0x43} {0x44}")
    out = r.reduce(reducepasses.DEFAULT)
    at = syms["s1"] + 3 - tune.load
    assert out.image[at : at + 2] == bytes([0x43, 0x44])
    assert r.cost < r.first
    run = reduce.measure(out, CAPS)
    assert reduce.cost(out, run) == r.cost


def test_one_song_reaches_another_song_through_a_stub(built, tmp_path):
    """One song reaches another song through a stub."""
    tune, syms = built
    r = reducer(tune, tmp_path, STUBBED)
    r.name = "one_song"
    for proposal in reducepasses.one_song(r):
        r.search(proposal)
    out = r.current
    assert out.head.songs == 1 and out.head.init_address == tune.load + len(tune.image)
    assert r.run.loads[syms["s3"]] and not r.run.loads[syms["seq"]]
    assert r.accepted[0]["header"]["songs"] == [2, 1]
    assert [b[1] for b in r.accepted[0]["bytes"]] == [None] * 5


def test_manifest_replays_to_the_reduced_tune(built, tmp_path):
    """Manifest replays to the reduced tune."""
    tune, _ = built
    src, out = tmp_path / "in.sid", tmp_path / "o" / "out.sid"
    src.write_bytes(tune.sid())
    args = [str(src), str(out), "--calls", "4096", "--max-cycles", "5000"]
    assert reduce.main([*args, "--test", f"{HOLDS} {0x61} {0x62}", "--seed", "3"]) == 0
    record = json.loads(out.with_suffix(".json").read_text("utf-8"))
    assert record["before"]["calls"] > record["after"]["calls"]
    assert record["seed"] == 3 and record["tests"] <= record["candidates"] + 1
    again = tmp_path / "again.sid"
    assert (
        reduce.main([str(src), str(again), "--replay", str(out.with_suffix(".json"))])
        == 0
    )
    assert again.read_bytes() == out.read_bytes()
    step = next(s for s in record["accepted"] if s["bytes"])
    step["bytes"][0][1] = 0x99
    with pytest.raises(ValueError):
        reduce.replay(tune, record)


def test_reduction_is_deterministic(built, tmp_path):
    """Reduction is deterministic."""
    tune, _ = built
    got = []
    for k in range(2):
        r = reducer(tune, tmp_path / str(k), f"{HOLDS} {0x51} {0x52}")
        got.append((r.reduce(reducepasses.DEFAULT).sid(), r.accepted))
    assert got[0] == got[1]


def test_a_metric_from_the_test_leads_the_cost(built, tmp_path):
    """A metric from the test leads the cost."""
    tune, _ = built
    r = reducer(tune, tmp_path, SIZED, metric=True)
    assert r.first.metric == len(tune.sid())
    r.reduce(("inert", "trim"))
    assert r.cost.metric == len(r.current.sid()) < r.first.metric
    with pytest.raises(ValueError, match="reduce-cost"):
        reducer(tune, tmp_path, "true", metric=True)


def test_a_failing_test_or_tune_is_refused(built, tmp_path, capsys):
    """A failing test or tune is refused."""
    tune, syms = built
    with pytest.raises(ValueError, match="test fails"):
        reducer(tune, tmp_path, "false")
    stuck = tune.poke([(syms["seq"], 0xFF), (syms["s3"], 0xFF)])
    with pytest.raises(ValueError, match="caps"):
        reducer(stuck, tmp_path)
    src = tmp_path / "in.sid"
    src.write_bytes(tune.sid())
    assert reduce.main([str(src), str(tmp_path / "o.sid"), "--test", "false"]) == 1
    assert reduce.main([str(src), str(tmp_path / "o.sid")]) == 2
    assert (
        reduce.main(
            [str(src), str(tmp_path / "o.sid"), "--test", "true", "--passes", "x"]
        )
        == 2
    )
    assert "unknown passes ['x']" in capsys.readouterr().err


def test_a_test_that_times_out_fails_and_a_path_placeholder_is_filled(tmp_path):
    """A test that times out fails and a path placeholder is filled."""
    slow = reduce.Test("sleep 5 #", tmp_path, timeout=0.2)
    assert slow(b"x") == (False, None)
    placed = reduce.Test("test -s {} && echo reduce-cost: 2.5 && echo", tmp_path)
    assert placed(b"x") == (True, 2.5) and placed.runs == 1


def test_subset_search_keeps_the_atoms_that_pass(built, tmp_path):
    """Subset search keeps the atoms that pass."""
    tune, syms = built
    r = reducer(tune, tmp_path, f"{HOLDS} 2 3")
    r.name = "inert"
    for proposal in reducepasses.inert(r):
        assert proposal.grain == 1
        assert r.search(proposal)
    coarse = reducepasses.Proposal(
        reducepasses.SUBSET, (((syms["unused"] + 1, 0),),) * 2, 2
    )
    assert not r.search(coarse)
    image = r.current.image
    at = syms["unused"] - tune.load
    assert image[at : at + 4] == bytes([0, 2, 3, 0])
    assert image[syms["dead"] - tune.load] == 0
    assert not r.search(reducepasses.Proposal(reducepasses.SUBSET, ()))


def test_bisect_finds_an_early_marker(built, tmp_path):
    """Bisect finds an early marker."""
    tune, syms = built
    r = reducer(tune, tmp_path, f"{HOLDS} {0x41} {0x42}")
    r.name = "sequences"
    segs = reducepasses.segments(r, syms["fetch"], 1)
    assert (syms["s1"], syms["s1"] + 7, (0xFF,)) in segs
    edits = tuple(((p, 0xFF),) for p in range(syms["s1"] + 1, syms["s1"] + 7))
    assert r.search(reducepasses.Proposal(reducepasses.BISECT, edits))
    assert r.current.image[syms["s1"] + 3 - tune.load] == 0xFF
    assert r.current.image[syms["s1"] + 2 - tune.load] == 0x42


def test_voices_gives_a_voice_anothers_table_entries(built, tmp_path):
    """Voices gives a voice anothers table entries."""
    tune, syms = built
    r = reducer(tune, tmp_path)
    assert reducepasses.voice_tables(r) == [
        tuple(range(syms["start"], syms["start"] + 3))
    ]
    r.name = "voices"
    for proposal in reducepasses.voices(r):
        r.search(proposal)
    at = syms["start"] - tune.load
    assert len(set(r.current.image[at : at + 3])) == 1
    assert r.cost.touched < r.first.touched


def test_reloads_name_the_immediate_and_the_duration_bytes(built, tmp_path):
    """Reloads name the immediate and the duration bytes."""
    tune, syms = built
    r = reducer(tune, tmp_path)
    got = reducepasses.reloads(r)
    assert got[syms["tempo"] + 2] == [syms["tempo"] + 1]
    durations = got[syms["note"] + 6]
    assert durations and set(durations) <= set(range(syms["dur"], syms["dur"] + 40))
    keys, call = reducepasses.traced(r)
    assert (
        len(keys) == len(call)
        and call[-1] == 2 * min(reducepasses.TRACED, r.run.calls) - 1
    )


def test_slice_replaces_instructions_the_test_does_not_need(built, tmp_path):
    """Slice replaces instructions the test does not need."""
    tune, syms = built
    r = reducer(tune, tmp_path)
    assert (syms["play"], 3) in reducepasses.instructions(r)
    r.reduce(("slice",))
    image = np.frombuffer(r.current.image, np.uint8)
    assert (image == reducepasses.NOP).sum() > 0 and r.cost < r.first
    assert reduce.measure(r.current, CAPS) is not None


def test_changes_record_header_bytes_and_length(built):
    """Changes record header bytes and length."""
    tune, _ = built
    new = replace(
        tune, head=tune.head.replace(songs=1), image=b"\x01" + tune.image[1:-2]
    )
    got = reduce.changes(tune, new)
    assert got["header"] == {"songs": [2, 1]}
    end = tune.load + len(tune.image)
    assert got["bytes"][0] == [tune.load, tune.image[0], 1]
    assert got["bytes"][-2:] == [
        [end - 2, tune.image[-2], None],
        [end - 1, tune.image[-1], None],
    ]
    assert reduce.replay(tune, {"accepted": [got]}) == new
