"""sidlifter/rowsdiff.py: song outcomes across two corpus runs."""

import _corpus as H

from sidlifter import rowsdiff


def test_compare(tmp_path, capsys):
    """The rows whose outcome changed between two runs, and those only one holds."""
    before = H.write_rows(
        tmp_path / "b",
        [
            {"path": "a", "song": 1, "exact": False, "mismatch": [3, "log", 1]},
            {"path": "a", "song": 2, "exact": True, "mismatch": None},
            {"path": "c", "song": 1, "skip": "init cycles"},
        ],
    )
    after = H.write_rows(
        tmp_path / "a",
        [
            {"path": "a", "song": 1, "exact": True, "mismatch": None},
            {"path": "a", "song": 2, "exact": False, "mismatch": [0, "memory", 5]},
            {"path": "c", "song": 1, "error": "boom"},
            {"path": "d", "song": 1, "exact": True},
            {
                "path": "e",
                "song": 1,
                "exact": False,
                "stop": [4, "interrupt", "video_irq"],
            },
        ],
    )
    assert rowsdiff.main([before, after]) == 0
    out = capsys.readouterr().out
    assert "| a | 1 | mismatch log | exact | None |" in out
    assert "| a | 2 | exact | mismatch memory | [0, 'memory', 5] |" in out
    assert (
        "| c | 1 | skip init cycles | error | None |" in out and "1  - -> exact" in out
    )
    assert "1  - -> interrupt video_irq" in out
