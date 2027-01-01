"""Verify branch joins and the evidence limits of partial snapshots."""

import json
from types import SimpleNamespace

from sidlifter import (
    stages,
    studyedges,
)


def test_edges(tmp_path, monkeypatch):
    """A sibling target and unrelated access must not inherit the guard or bound."""
    a, b = tmp_path / "a", tmp_path / "b"
    for root in (a, b):
        root.mkdir()
        (root / stages.INFO).write_text("{}", encoding="utf-8")
        (root / stages.FACTS).write_text('{"sides":[]}', encoding="utf-8")
    table = {"start": 10, "end": 20, "stride": 2, "sites": ["R$1234", "R$1000"]}
    layout = {"objects": [{"tables": [table], "proof": {"kind": "flow"}}]}
    (b / stages.LAYOUT).write_text(json.dumps(layout), encoding="utf-8")
    info = {
        "trap_info": {"7": {"guards": [{"from": 2, "at": 3}]}},
        "overruns": [{"pc": 123, "ok": [[10, 20]]}],
    }
    (b / stages.INFO).write_text(json.dumps(info), encoding="utf-8")
    left, right = stages.Snapshot(a), stages.Snapshot(b)
    record = SimpleNamespace(path=(0x1234, 2))
    syn = SimpleNamespace(
        evidence=SimpleNamespace(records={(2, 3): record}),
        runs=[SimpleNamespace(side=(2, 4), overreads=((123, 10, 21),))],
    )
    monkeypatch.setattr(right, "pickle", lambda _: syn)
    x, y = studyedges.compare(left, right, [{"side": [2, 4]}])
    assert x["before"]["traps"] == [] and x["after"]["traps"] == [7]
    assert [row["pc"] for row in x["after"]["bounds"]] == [0x1234]
    assert y["after"]["traps"] == [] and y["after"]["bounds"][0]["pc"] == 123
