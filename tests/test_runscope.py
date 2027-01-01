"""Tests for sidlifter/runscope.py and the scope the lift, ask and stages hold: documented
lengths, calls given, forever, and the fall back from a length no file documents."""

import argparse
import hashlib
import json
import sys
from types import SimpleNamespace

import pytest
from pysidtracker.songlength import calls_per_second

from test_reduce import player

from sidlifter import (
    ask,
    reprocheck,
    runscope,
    sidtrace,
    stagediff,
    transliterate,
)


def hvsc(root, lengths):
    """An HVSC root under `root` documenting `lengths` (``{SID bytes: text}``)."""
    docs = root / "DOCUMENTS"
    docs.mkdir(parents=True, exist_ok=True)
    lines = [f"; x\n{hashlib.md5(d).hexdigest()}={t}\n" for d, t in lengths.items()]
    (docs / "Songlengths.md5").write_text("".join(lines), encoding="latin-1")
    return root


@pytest.fixture(scope="module", name="psid")
def fixture_psid():
    """The synthetic player with two songs."""
    return player()[0]


def test_documented_is_the_length_in_calls(psid, tmp_path):
    """A listed song's calls are its seconds at the tune's rate rounded up, no fewer than
    the comparison's (`sidtrace.song_calls`); a song past the list, a file not listed and
    a root with no list have none."""
    root = hvsc(tmp_path, {psid: "0:10 0:02.5"})
    rate = calls_per_second(psid, 1)
    assert 50 < rate < 50.2 and runscope.documented(psid, 0, root) == 502
    lengths = runscope.read_songlengths(root / "DOCUMENTS" / "Songlengths.md5")
    assert runscope.song_calls(psid, 2, lengths) == 126
    with pytest.raises(ValueError, match="song 0"):
        runscope.song_calls(psid, 0, lengths)
    assert 0 <= 502 - sidtrace.song_calls(psid, 0, root) <= 1
    assert 0 < runscope.documented(psid, 1, root) < runscope.documented(psid, 0, root)
    with pytest.raises(ValueError, match="song 3"):
        runscope.documented(psid, 2, root)
    partial = hvsc(tmp_path / "partial", {psid: "0:10"})
    assert runscope.documented(psid, 1, partial) is None
    assert runscope.documented(psid + b"x", 0, root) is None
    assert runscope.documented(psid, 0, tmp_path / "none") is None


def test_a_limit_shortens_a_length_and_stands_for_one(psid, tmp_path):
    """Each song is held to the limit where it is longer or not listed."""
    root = hvsc(tmp_path, {psid: "0:10 0:02"})
    songs = [(psid, 0), (psid, 1)]
    held = runscope.held(runscope.Asked("length", None, root, 5), songs)
    whole = runscope.documented(psid, 1, root)
    assert held.calls == (251, whole) and held.why.endswith(f"{root}, at most 5 s")
    other = runscope.held(runscope.Asked("length", None, root, 5), [(psid + b"x", 1)])
    assert other.mode == "length" and other.calls == (251,)
    assert runscope.seconds(psid, 1, tmp_path / "none", 5) == 5
    parser = argparse.ArgumentParser()
    runscope.arguments(parser)
    args = ["--scope", "length", "--limit", "2.5"]
    assert runscope.asked(parser.parse_args(args), root).limit == 2.5
    for wrong in (["--limit", "2"], [*args, "--calls", "3"], [*args[:3], "0"]):
        with pytest.raises(SystemExit):
            runscope.asked(parser.parse_args(wrong))


def test_held_by_what_is_asked(psid, tmp_path, capsys):
    """Calls given win; forever is the default and may be asked; a length is each song's
    documented calls."""
    root = hvsc(tmp_path, {psid: "0:10 0:02"})
    songs = [(psid, 0), (psid, 1)]
    assert runscope.held(None, songs) == runscope.Held("forever", None, "default")
    assert runscope.held(runscope.Asked("forever"), songs).why == "asked"
    given = runscope.held(runscope.Asked("length", 7, root), songs)
    assert (given.mode, given.calls, given.why) == ("calls", (7, 7), "given")
    assert runscope.held(runscope.Asked(calls=[3, 4]), songs).calls == (3, 4)
    with pytest.raises(ValueError, match="3 call counts for 2 states"):
        runscope.held(runscope.Asked(calls=(1, 2, 3)), songs)
    length = runscope.held(runscope.Asked("length", hvsc=root), songs)
    assert length.mode == "length" and length.calls == tuple(
        runscope.documented(psid, s, root) for s in (0, 1)
    )
    assert length.line().endswith(f"calls (Songlengths.md5 under {root})")
    assert capsys.readouterr().err == ""


def test_an_undocumented_length_is_forever_and_says_so(psid, tmp_path, capsys):
    """A length asked of a song no list documents holds every call, said on stderr and
    in the scope's reason."""
    root = hvsc(tmp_path, {psid: "0:10"})
    got = runscope.held(runscope.Asked("length", hvsc=root), [(psid, 0), (psid, 1)])
    assert (got.mode, got.calls) == ("forever", None)
    assert got.why == f"no documented length of state 1 under {root}"
    assert capsys.readouterr().err == f"scope: forever, {got.why}\n"
    assert got.over([5]).calls is None


def test_certify_plays_the_calls_or_proves_every_call(monkeypatch):
    """The calls reach deity_informant_evidence only where the scope has them."""
    seen = []
    monkeypatch.setattr(
        runscope.runfacts, "certify", lambda *a, **kw: seen.append((a, kw))
    )
    runscope.certify([b"s"], 0x1000, (), runscope.Held("forever"))
    runscope.certify([b"s", b"t"], 0x1000, (), runscope.Held("calls", (3, 4)))
    inputs = {"inputs": runscope.INPUTS}
    assert seen[0] == (([b"s"], 0x1000, ()), inputs)
    assert seen[1] == (([b"s", b"t"], 0x1000, ()), {"calls": [3, 4], **inputs})


def test_spelling_and_options():
    """The scope for reading, and the command line's options as what is asked."""
    assert runscope.spell(None) == "unknown"
    held = runscope.Held("length", (10, 20), "listed")
    assert held.line() == "length 10 20 calls (listed)"
    assert held.over([1, 2]).json() == {
        "mode": "length",
        "calls": [1, 2],
        "why": "listed",
    }
    p = argparse.ArgumentParser()
    runscope.arguments(p)
    args = p.parse_args(["--scope", "length", "--calls", "0x10,20", "--hvsc", "H"])
    assert runscope.asked(args) == runscope.Asked("length", (16, 20), "H")
    q = argparse.ArgumentParser()
    runscope.arguments(q, hvsc=False)
    assert runscope.asked(q.parse_args(["--calls", "9"])) == runscope.Asked(None, 9)


def test_lift_scope_follows_the_states(psid, tmp_path):
    """Each start state takes its own song's length, a variant's from the variant; images
    several states share are held over the most calls of them."""
    other = psid + b"\0"
    root = hvsc(tmp_path, {psid: "0:10 0:02", other: "0:01 0:20"})
    states = [SimpleNamespace(label=s, memory=m) for s, m in ((1, b"b"), (0, b"a"))]
    states += [SimpleNamespace(label=(0, 1), memory=b"a")]
    ask_ = runscope.Asked("length", hvsc=root)
    held = transliterate.play_scope(states, psid, (other,), ask_)
    want = [(psid, 1), (psid, 0), (other, 1)]
    assert held.calls == tuple(runscope.documented(d, s, root) for d, s in want)
    images, over = transliterate.distinct(states, held)
    assert images == [b"a", b"b"] and over.calls == (held.calls[2], held.calls[0])
    forever = transliterate.distinct(states, runscope.Held("forever"))[1]
    assert forever.calls is None


def test_ask_says_the_scope_and_hands_it_to_another_stack(psid, tmp_path, capsys):
    """The answer's line ends with the scope held, under ``--stack`` too."""
    sid = tmp_path / "t.sid"
    sid.write_bytes(psid)
    assert ask.main([str(sid), "open:10", "--calls", "5,6"]) == ask.YES
    said = "yes open:10: 22 calls over 2 states; scope calls 5 6 calls (given)\n"
    assert capsys.readouterr().out == said
    env = f"PYTHONPATH={':'.join(sys.path)} {sys.executable}"
    args = [str(sid), "open:10", "--stack", env, "--scope", "forever", "--calls", "7"]
    assert ask.main(args) == ask.YES
    assert capsys.readouterr().out == ""
    assert ask.scope_of(ask.Stack(b"junk")) == "unknown"


def test_reprocheck_entries_name_their_scope(psid, tmp_path, capsys):
    """An entry's calls and scope reach its question; entries of one tune under two
    scopes are two stacks."""
    (tmp_path / "t.sid").write_bytes(psid)
    rows = [
        {"name": "a", "sid": "t.sid", "question": "open:4096", "calls": [5, 6]},
        {"name": "b", "sid": "t.sid", "question": "open:4096", "scope": "forever"},
    ]
    config = tmp_path / "set.json"
    config.write_text(json.dumps(rows), "utf-8")
    assert [e[4] for e in reprocheck.entries(config)] == [
        (None, (5, 6)),
        ("forever", None),
    ]
    assert reprocheck.main([str(config)]) == 0
    a, b = capsys.readouterr().out.splitlines()
    assert a.endswith("; scope calls 5 6 calls (given)")
    assert b.endswith("; scope forever (asked)")


def test_stagediff_names_two_scopes():
    """Two snapshots held over different scopes say so before their stages."""
    stamps = [
        {"scope": {"mode": "forever", "calls": None, "why": "asked"}},
        {"scope": {"mode": "calls", "calls": [9], "why": "given"}},
    ]
    rec = {"first": None, "stages": dict.fromkeys(stagediff.STAGES, {}), "needs": []}
    said = stagediff.text(rec | {"stamps": stamps})
    assert said[:2] == ["first none", "scope forever (asked) -> calls 9 calls (given)"]
    assert len(stagediff.text(rec | {"stamps": stamps[:1] * 2})) == len(said) - 1


def test_calls_given_are_the_facts_of_those_calls(psid):
    """The facts of a count of calls say so in each state's record, and hold no more than
    the facts of every call."""
    played = ask.Stack(psid, runscope.Asked(calls=(30, 40)))
    assert [c["scope"] for c in played.song.certificates] == [
        {"calls": 30},
        {"calls": 40},
    ]
    assert {c["form"] for c in played.song.certificates} == {"played"}
    every = ask.Stack(psid, runscope.Asked("forever")).song
    assert played.song.executed <= every.executed
    assert all(at <= every.accesses[key] for key, at in played.song.accesses.items())
    assert ask.answer(played, "count:calls>=40")[0] == ask.YES
