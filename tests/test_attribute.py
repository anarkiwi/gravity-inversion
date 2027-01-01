"""Corpus grouping, reproducibility and dominance."""

import json
import sys

import pytest

from sidlifter import attribute


def test_archive(tmp_path, monkeypatch):
    """Duplicate lifts count separately while the same family contributes once."""
    sample = {}
    for key, family in zip("bac", ["A", "A", "*Unidentified*"]):
        path = tmp_path / key
        path.mkdir()
        (path / "lift.c").write_text(
            f"int f(int x){{ int {key}=x; if({key}) return 0; return 1; }}"
        )
        sample[key] = {"family": family, "interrupt": key == "c"}
    sample["missing"] = {"family": "B", "interrupt": True}
    sample["skip"] = {"failure": "discovery"}
    (tmp_path / "sample.json").write_text(json.dumps({"selected": sample}))
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        sys, "argv", ["attribute", str(tmp_path), str(output), "-j", "2"]
    )
    with pytest.raises(SystemExit, match="1 incomplete"):
        attribute.main()
    data = json.loads(output.read_text())
    assert data["lifts"] == 3
    assert list(data["failures"]) == ["missing"]
    for rows in data["metrics"].values():
        (row,) = rows
        assert row["families"] == 1
        assert row["sites"] == row["cost"] == row["tunes"] == 3
        assert row["example"][:2] == ["a", "f"]
    assert data["metrics"]["temporary"][0]["copies"] == 3
    sys.argv.extend(["--mode", "play"])
    attribute.main()
    assert json.loads(output.read_text())["lifts"] == 2


def test_frontier():
    """Tradeoffs and ties survive while weak dominance eliminates a row."""
    rows = [
        {"cost": c, "sites": s, "families": f, "copies": k}
        for c, s, f, k in [
            (5, 3, 1, 0),
            (5, 3, 1, 0),
            (4, 3, 1, 0),
            (3, 3, 2, 0),
            (2, 2, 1, 1),
        ]
    ]
    attribute.frontier(rows)
    assert [row["frontier"] for row in rows] == [True, True, False, True, True]


def test_tune_counts(tmp_path):
    """One tune can contribute many sites to a motif across distinct functions."""
    path = tmp_path / "lift.c"
    path.write_text(
        "int f(int x){if(x) return 1; return 0;}\n"
        "int g(int a){if(a) return 2; return 0;}\n"
    )
    family, counts, sites = attribute.attempt((path, "F"))
    assert family == "F"
    (key,) = counts
    assert counts[key] == {"cost": 2, "sites": 2, "copies": 0}
    assert sites[key][1:] == ("f", 1, 14)
    bad, error = attribute.attempt((tmp_path / "absent.c", "F"))
    assert bad == tmp_path.name and "absent.c" in error


def test_example(tmp_path, monkeypatch):
    """Follow the digest and function of an example to its graph."""
    (tmp_path / "sample.json").write_text('{"selected":{"item":{"family":"F"}}}')
    (tmp_path / "item").mkdir()
    (tmp_path / "item/lift.c").write_text("int f(int x){if(x)return 1;return 0;}")
    output = tmp_path / "graph.json"
    monkeypatch.setattr(
        sys, "argv", ["attribute", str(tmp_path), str(output), "--graph", "item", "f"]
    )
    attribute.main()
    data = json.loads(output.read_text())
    assert data["syntax"][data["charges"][0]["node"]]["kind"] == "If"
