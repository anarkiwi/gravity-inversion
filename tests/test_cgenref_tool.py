"""sidlifter/cgenref.py: output references of the tunes and fuzz players, and their diff."""

import json
import sys

import numpy as np
import pytest

from sidlifter import cgenref


def test_acme_is_the_interpreters_own(tmp_path, monkeypatch):
    """The assembler is the running environment's, whatever PATH holds; else PATH's."""
    (tmp_path / "python").touch()
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    assert cgenref.acme() == "jennings-acme"
    (tmp_path / "jennings-acme").touch()
    assert cgenref.acme() == str(tmp_path / "jennings-acme")


def test_canonical_is_json_of_the_values():
    """Keys become strings, sets sorted, arrays and buffers their values."""
    info = {(1, "a"): {3, 1, 2}, "b": np.arange(3), "c": b"\x01\xff", "d": np.int64(7)}
    got = cgenref.canonical(info)
    assert got == {"(1, 'a')": [1, 2, 3], "b": [0, 1, 2], "c": "01ff", "d": 7}
    assert json.loads(json.dumps(got)) == got
    assert cgenref.canonical(range(2)) == [0, 1] and cgenref.canonical(len) == repr(len)


def _tree(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def test_diff_counts_changed_and_missing_cases(tmp_path, capsys):
    """A changed file and one only one output holds each count; files outside ``gi/`` not."""
    ref = _tree(
        tmp_path / "ref", {"gi/a.c": "x\n", "gi/b.h": "y\n", "other/k.c": "t\n"}
    )
    same = _tree(
        tmp_path / "same", {"gi/a.c": "x\n", "gi/b.h": "y\n", "other/j.c": "u\n"}
    )
    assert cgenref.diff(ref, same) == 0
    assert "0 differing of 2 common files" in capsys.readouterr().out
    new = _tree(tmp_path / "new", {"gi/a.c": "z\n"})
    assert cgenref.diff(ref, new) == 2
    out = capsys.readouterr().out
    assert "-x" in out and "+z" in out and "gi/b.h: only in" in out
    assert cgenref.main(["diff", str(ref), str(new)]) == 1


def test_split_translations_are_written_as_one_text(tmp_path):
    """A translation as units ``{file: text}`` is written as one ``.c``, unit by unit; the
    info without its timings."""
    cgenref.write(
        tmp_path, "n", {"b.c": "B\n", "a.c": "A\n"}, "h", {"times": {}, "k": {2, 1}}
    )
    assert (tmp_path / "n.c").read_text() == "/* a.c */\nA\n/* b.c */\nB\n"
    assert json.loads((tmp_path / "n.json").read_text()) == {"k": [1, 2]}


def test_cases_are_the_tunes_and_fuzz_seeds():
    """Every tune and each fuzz style's seeds."""
    got = cgenref.cases()
    assert got[: len(cgenref.TUNES)] == list(cgenref.TUNES)
    assert "fuzz:loop:0" in got and len(set(got)) == len(got)


@pytest.mark.local_library
def test_gen_translates_each_case(tmp_path, monkeypatch):
    """``gen`` writes each case's lift, the assembled tune's and a fuzz player's; two runs of
    one environment do not differ."""
    monkeypatch.setattr(
        cgenref, "cases", lambda: ["fuzz:loop:0", "commando", "incoherent"]
    )
    for out in ("a", "b"):
        assert cgenref.main(["gen", str(tmp_path / out), "-j", "2"]) == 0
    names = sorted(p.name for p in (tmp_path / "a" / "gi").iterdir())
    cases = ("commando", "fuzz_loop_0", "incoherent")
    assert names == [f"{n}.{x}" for n in cases for x in ("c", "h", "json")]
    assert (
        '#include "incoherent.h"'
        in (tmp_path / "a" / "gi" / "incoherent.c").read_text()
    )
    assert cgenref.diff(tmp_path / "a", tmp_path / "b") == 0
