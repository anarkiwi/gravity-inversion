"""Baseline cohort selection retains the evidence for excluded SIDs."""

import json

import pytest

from sidlifter import (
    hvsc_discovery,
    liftstudy,
    studyscreen,
)


def test_screen(tmp_path, monkeypatch):
    """Preserve failures and reproduce the exact cohort through discovery planning."""
    source = tmp_path / "run"
    source.mkdir()
    out = tmp_path / "dev"
    selected = {}
    outcomes = {"a": "ok", "b": "trap", "c": "error", "d": "mismatch", "e": "ok"}
    for key in outcomes:
        (source / key).mkdir()
        selected[key] = {"family": "F", "variants": [key], "path": key + ".sid"}
    selected["f"] = dict(selected["a"], failure="timeout")
    data = {"calls": 100, "scope": None, "lifted": 5, "selected": selected}
    (source / "sample.json").write_text(json.dumps(data), encoding="utf-8")

    def replay(path, sid, calls):
        assert sid == tmp_path / (path.name + ".sid")
        assert calls == 100
        return {"status": outcomes[path.name]}

    monkeypatch.setattr(studyscreen.studyreplay, "replay", replay)
    assert (
        studyscreen.main([str(source), str(tmp_path), "--out", str(out), "--jobs", "2"])
        == 0
    )
    record = liftstudy.read(out / "screen.json")["selected"]
    assert record["f"]["failure"] == "timeout"
    assert {
        k: v["replay"]["status"] for k, v in record.items() if "replay" in v
    } == outcomes
    frozen = liftstudy.manifest(out)
    assert frozen["represented"] == {"F": 2}
    assert set(frozen["selected"]) == {"a", "e"}
    for key in frozen["selected"]:
        assert (out / key).samefile(source / key)
    plan = tmp_path / "plan"
    assert (
        hvsc_discovery.main(
            [
                str(tmp_path),
                "--plan",
                "--catalog",
                str(out / "catalog.json"),
                "--sample",
                "6",
                "--calls",
                "100",
                "--out",
                str(plan),
            ]
        )
        == 0
    )
    assert liftstudy.design(liftstudy.read(plan / "sample.json")) == liftstudy.design(
        frozen
    )


def test_empty(tmp_path):
    """Reject plans, unspecified replay scope and empty cohorts."""
    out = tmp_path / "dev"
    args = [str(tmp_path), str(tmp_path), "--out", str(out)]
    data = {"calls": None, "selected": {"a": {"failure": "timeout"}}}
    manifest = tmp_path / "sample.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete"):
        studyscreen.main(args)
    data["lifted"] = 0
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit):
        studyscreen.main(args)
    data["calls"] = 100
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert studyscreen.main(args) == 1
    assert not (out / "sample.json").exists()
    assert liftstudy.read(out / "screen.json") == data
