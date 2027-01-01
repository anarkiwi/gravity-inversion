"""Quality and attribution across compact and full snapshots."""

import json

from sidlifter import (
    liftmetrics,
    stages,
)


def test_measure(tmp_path):
    """Count all functions and distinguish traps from safety defects."""
    info = {
        "traps": {"1": ["deopt", 1]},
        "overruns": [],
        "unbounded": [],
        "unmirrored": [2],
        "unknown_access": True,
    }
    (tmp_path / stages.INFO).write_text(json.dumps(info), encoding="utf-8")
    (tmp_path / stages.C).write_text(
        "int f(int x) { return x; }\nint g(int y) { return y + 1; }\n",
        encoding="utf-8",
    )
    result = liftmetrics.measure(tmp_path)
    assert result["statements"] == 2
    assert result["traps"] == result["unmirrored"] == result["unknown_access"] == 1
    assert result["overruns"] == result["unbounded"] == 0


def test_evidence(tmp_path):
    """A missing facts record cannot support claims about the first changed stage."""
    a, b = tmp_path / "a", tmp_path / "b"
    for path in (a, b):
        path.mkdir()
        for name in (stages.INFO, stages.STAMP):
            (path / name).write_text("{}", encoding="utf-8")
    (b / stages.INFO).write_text('{"fixed":[123]}', encoding="utf-8")
    assert not liftmetrics.evidence(a, b)
    for path in (a, b):
        (path / stages.FACTS).write_text('{"song":{}}', encoding="utf-8")
    result = liftmetrics.evidence(a, b)
    assert result["first"] == "S4"
    assert result["stages"]["S4"]["fixed"] == [123]
