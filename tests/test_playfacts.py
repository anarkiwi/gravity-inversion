"""Tests for tools/playfacts.py on test_reduce's synthetic player."""

import json

import pytest
from pypsid import write_psid

import playfacts
import runscope
from _stack import aw080
from test_reduce import player

#: Play loads a volatile address: no stack certifies it.
VOICE3 = bytes.fromhex("ad1bd48d00d460")


@pytest.fixture(scope="module", name="psid")
def fixture_psid():
    """The synthetic player with two songs."""
    return player()[0]


def test_measure_holds_the_scope_and_each_states_record(psid):
    """Every call by default: both songs' records, their calls and the facts' counts."""
    rec = playfacts.measure(psid)
    assert rec["scope"] == {"mode": "forever", "calls": None, "why": "default"}
    assert rec["states"] == 2 and [r["song"] for r in rec["records"]] == [0, 1]
    assert all(r["calls"] > 0 for r in rec["records"])
    assert rec["executed"] > 0 and rec["accesses"] >= rec["executed"] > rec["states"]
    said = playfacts.line("t", rec)
    assert said.startswith("t: scope forever (default); ")
    assert f"2 states, {sum(r['calls'] for r in rec['records'])} calls" in said


def test_command_line_reports_each_tune_and_fails_on_a_refusal(psid, tmp_path, capsys):
    """One line per tune and the records as JSON; exit 1 where a tune's facts are refused."""
    good, bad = tmp_path / "good.sid", tmp_path / "bad.sid"
    good.write_bytes(psid)
    bad.write_bytes(write_psid(load=0x1000, init=0x1006, play=0x1000, image=VOICE3))
    out = tmp_path / "o.json"
    assert playfacts.main([str(good), "--json", str(out)]) == 0
    assert capsys.readouterr().out.startswith("good: scope forever (default); ")
    assert json.loads(out.read_text("utf-8"))[str(good)]["states"] == 2
    assert playfacts.main([str(good), str(bad), "--scope", "forever"]) == 1
    said = capsys.readouterr().out.splitlines()
    assert said[0].startswith("good: scope forever (asked); ")
    assert (
        said[1].startswith("bad: scope forever (asked); ") and "; refused: " in said[1]
    )


@aw080
def test_calls_given_are_played(psid):
    """A count given is each state's calls, its record's form and its scope."""
    rec = playfacts.measure(psid, runscope.Asked(calls=(30, 40)))
    assert rec["scope"]["mode"] == "calls"
    assert [(r["form"], r["calls"], r["scope"]) for r in rec["records"]] == [
        ("played", 30, {"calls": 30}),
        ("played", 40, {"calls": 40}),
    ]
    assert "70 calls, forms played" in playfacts.line("t", rec)
