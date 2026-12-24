"""Cursor recovery on synthetic repeated functions."""

import json
import sys

import pytest

from cursorstudy import main, study


def cohort(root, case, family):
    """Create a frozen single-case selection."""
    root.mkdir()
    (root / "sample.json").write_text(
        json.dumps({"selected": {case: {"family": family}}})
    )
    (root / case).mkdir()
    return root


@pytest.mark.parametrize("case,family", [("same", "new"), ("new", "same")])
def test_overlap(tmp_path, case, family):
    """Check both leakage conditions before loading source."""
    dev = cohort(tmp_path / "dev", "same", "same")
    test = cohort(tmp_path / "test", case, family)
    with pytest.raises(ValueError, match="overlapping"):
        study(dev, test)


def test_transitions(tmp_path):
    """Distinguish a reset, a hold, and a separate unclassified assignment."""
    dev = cohort(tmp_path / "dev", "a", "first")
    test = cohort(tmp_path / "test", "b", "second")
    (test / "b/lift.c").write_text(
        """typedef unsigned char byte;
static byte pos[3], data[256];
void tick(byte lane, byte skip) {
    if (skip) { pos[lane] = 7; return; }
    for (;;) {
        byte tag = data[pos[lane]];
        if (tag == 17) { pos[lane] = 2; continue; }
        if (tag != 31) pos[lane]++;
        break;
    }
}
"""
    )
    (cursor,) = study(dev, test)["b"]["cursors"]
    assert cursor["cell"] == "pos[lane]"
    assert [s["line"] for s in cursor["other_writes"]] == [4]
    (step,) = cursor["transitions"]
    assert step["stride"] == 1
    assert step["access"] == "data[pos[lane]]"
    assert [h["sentinel"] for h in step["holds"]] == [31]
    (retry,) = step["retries"]
    assert (retry["sentinel"], retry["restart"]) == (17, 2)


def test_empty_report(tmp_path, monkeypatch, capsys):
    """Retain negative cases in the CLI denominator."""
    dev = cohort(tmp_path / "dev", "a", "first")
    test = cohort(tmp_path / "test", "b", "second")
    (test / "b/lift.c").write_text("void tick(void) {}\n")
    monkeypatch.setattr(sys, "argv", ["cursorstudy", str(dev), str(test)])
    main()
    assert json.loads(capsys.readouterr().out) == {
        "b": {"family": "second", "cursors": []}
    }
