"""sidlifter/smclabel.py, wpsong.py and calldiff.py over a small HVSC-like tree."""

import json

import pytest

from test_wpcorpus_tool import FLAT, IRQ, sid, tree

from sidlifter import (
    calldiff,
    smclabel,
    wpsong,
)
from sidlifter.c64host.oracle import core

pytestmark = pytest.mark.skipif(
    not core(), reason="needs vagrant-moses' native machine"
)


def test_label_tune_rows_and_summary(tmp_path):
    """A PSID with play and an interrupt-driven tune are labelled with their cells; a broken
    file is skipped; the summary counts each and every lift-gap reason."""
    root = tree(tmp_path / "hvsc")
    rows = [smclabel.label_tune(p, 5, 200_000) for p in smclabel.tunes(root)]
    by = {r["path"].rsplit("/", 1)[1]: r for r in rows}
    assert by["bad.sid"] == {"path": str(root / "bad.sid"), "skip": "not sid-callable"}
    assert by["flat.sid"]["kind"] == "PSID" and by["flat.sid"]["returned"]
    assert by["irq.sid"]["kind"] == "PSID" and by["irq.sid"]["cells"]
    s = smclabel.summary(rows)
    assert (s["tunes"], s["labelled"], s["skipped"], s["errors"]) == (4, 3, 1, 0)
    assert sum(s["per_reason"].values()) >= s["labelled"]
    assert len(smclabel.tunes(root, sample=2, seed=1)) == 2


def test_guarded_and_failed_rows():
    """A job that raises gives a row naming its tune and its error."""
    row = smclabel.guarded(lambda p: 1 / 0, ("t.sid",), cut=20)
    assert row == {
        "path": "t.sid",
        "error": repr(ZeroDivisionError("division by zero"))[:20],
    }
    assert smclabel.failed_path(("t.sid", 1), "timeout") == {
        "path": "t.sid",
        "error": "timeout",
    }


def test_main_writes_rows_and_summary(tmp_path, capsys):
    """The CLI labels every tune in a pool and prints the summary; ``--out`` holds the rows."""
    root, out = tree(tmp_path / "hvsc"), tmp_path / "rows.jsonl"
    args = [str(root), "--jobs", "2", "--frames", "5", "--out", str(out)]
    assert smclabel.main(args) == 0
    assert json.loads(capsys.readouterr().out)["tunes"] == 4
    assert len(out.read_text().splitlines()) == 4


def test_wpsong_runs_one_song(tmp_path, capsys):
    """One song's row through the pipeline in-process, its calls capped; ``--out`` the row."""
    root, out = tree(tmp_path / "hvsc"), tmp_path / "row.json"
    args = [str(root), "flat.sid", "--song", "2", "--calls", "20", "--out", str(out)]
    assert wpsong.main(args) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["mode"] == "flat" and got["calls"] <= 20 and got["error"] is None
    assert json.loads(out.read_text())["song"] == 2


def test_calldiff_of_an_agreeing_song(tmp_path, capsys):
    """A song whose lift agrees with the machine reports no difference."""
    root = tree(tmp_path / "hvsc")
    assert calldiff.main([str(root), "flat.sid", "--calls", "20"]) == 0
    assert "check: None" in capsys.readouterr().out


def test_first_difference_and_show(capsys):
    """The first entry two device logs differ at by address, value and direction, else the
    shorter's length; a log's entries around an index."""
    a = [(0xD400, 1, 0, True), (0xD401, 2, 9, True)]
    assert (
        calldiff.first_difference(a, [(0xD400, 1, 5, True), (0xD401, 3, 9, True)]) == 1
    )
    assert calldiff.first_difference(a, a[:1]) == 1
    assert calldiff.first_difference(a, a) == 2
    calldiff.show("lift", a, 1)
    assert capsys.readouterr().out.split() == [
        "lift",
        "[('0xd400',",
        "1,",
        "True),",
        "('0xd401',",
        "2,",
        "True)]",
    ]


def test_sids_of_the_tree_are_callable():
    """The tree's tunes parse as the labelling reads them."""
    kind, img, init, play, songs = smclabel.sidfile(sid(FLAT, 0x100B, songs=2))
    assert (kind, init, play, songs) == ("PSID", 0x1000, 0x100B, 2)
    assert img[0x1000 : 0x1000 + len(FLAT)] == FLAT
    assert smclabel.sidfile(sid(IRQ, 0))[3] == 0
