"""Verify player-balanced sampling and real lift discovery on generated PSIDs."""

import json
import shutil

import pytest
from jennings_handler import triage

import discovery
import hvsc_discovery as survey
import residue


def test_balance():
    """Common routines get one pick per round, unseen variants precede repeats."""
    files = {
        str(i): {"family": "popular", "variants": ["normal" if i else "rare"]}
        for i in range(10)
    }
    files["x"] = {"family": "x", "variants": []}
    files["y"] = {"family": "y", "variants": []}
    order = list(survey.sample(files, 3))
    assert sorted(order) == sorted(files)
    assert order == list(survey.sample(dict(reversed(list(files.items()))), 3))
    assert {"x", "y"} <= set(order[:3])
    assert "0" in order[:4]
    folds = [set(survey.sample(files, seed, seed, 2)) for seed in range(2)]
    assert set.union(*folds) == set(files)
    assert not set.intersection(*folds)
    assert any(set(map(str, range(10))) <= fold for fold in folds)


def test_weight():
    """Two lifts of one player together have the weight of one other player."""
    groups = {
        ("stride", "pair"): [{"target": t, "operations": 2} for t in "aab"],
        ("stride", "single"): [{"target": "c", "operations": 4}],
    }
    single, pair = discovery.rank(groups, {"a": "P", "b": "P", "c": "Q"})
    assert single["frontier"] and not pair["frontier"]
    assert single["breadth"] == pair["breadth"] == 1
    assert pair["work"] == 3 and single["work"] == 4


def test_survey(tmp_path):
    """Check the manifest, content identity, live scanner and emitted C census."""
    path = tmp_path / "source.sid"
    path.write_bytes(residue.fuzz_psid("fuzz-loop-0"))
    (tmp_path / "copy.sid").write_bytes(path.read_bytes())
    (tmp_path / "invalid.sid").write_bytes(b"invalid")
    out = tmp_path / "out"
    args = [str(tmp_path), "--out", str(out), "--sample", "1"]
    with pytest.raises(SystemExit):
        survey.main([*args, "--fold", "2"])
    assert survey.main([*args, "--plan"]) == 0
    assert survey.main(args) == 0
    report = json.loads((out / "sample.json").read_text(encoding="utf-8"))
    assert report["omitted"] == {"invalid": 1, "duplicate": 1}
    base = shutil.copytree(out, tmp_path / "base")
    assert survey.main(["--out", str(out), "--rescan", "--against", str(base)]) == 0
    delta = json.loads((out / "delta.json").read_text(encoding="utf-8"))
    assert delta["paired"] == 1 and not delta["changes"]
    assert report["eligible"] == report["lifted"] == 1
    (key,) = report["selected"]
    rows = json.loads((out / "discovery.json").read_text(encoding="utf-8"))
    assert rows and all(row["breadth"] == 1 for row in rows)
    assert (out / key / "lift.c").exists()
    facts = json.loads((out / key / "facts.json").read_text(encoding="utf-8"))
    evidence = triage.Evidence(facts)
    pc, store, addr = facts["song"]["access"][0]
    assert ("access", (pc, store, addr)) in evidence.accesses(addr)
    assert evidence.record("access", (pc, store, addr))["origin"] == "song"
    (tmp_path / report["selected"][key]["path"]).write_bytes(b"changed")
    assert survey.main(args) == 1
    failed = json.loads((out / "sample.json").read_text(encoding="utf-8"))
    assert "SID changed" in failed["selected"][key]["failure"]


def test_paired(tmp_path):
    """A failure contributes to coverage alone, never a disappearance."""
    report = {
        "scope": None,
        "calls": None,
        "selected": {"a": {}, "b": {"failure": "timeout"}},
    }
    old = {**report, "selected": {"a": {}, "b": {}}}
    (tmp_path / "sample.json").write_text(json.dumps(old), encoding="utf-8")
    rows = [{"kind": "stride", "id": "foo", "sites": [{"target": "b"}]}]
    (tmp_path / "discovery.json").write_text(json.dumps(rows), encoding="utf-8")
    assert survey.paired(tmp_path, report, []) == {
        "paired": 1,
        "lost": ["b"],
        "gained": [],
        "changes": [],
    }
    with pytest.raises(ValueError, match="scope"):
        survey.paired(tmp_path, {**report, "calls": 2}, [])


def test_interrupt_scope(tmp_path):
    """The bounded IRQ translation has its own explicit catalog."""
    data = bytearray(residue.fuzz_psid("fuzz-loop-0"))
    data[12:14] = bytes(2)
    src = tmp_path / "interrupt.sid"
    src.write_bytes(data)
    hits = tmp_path / "ids.json"
    hits.write_text(json.dumps({str(src): ["player", "variant"]}), encoding="utf-8")
    args = [
        str(tmp_path),
        "--sample",
        "1",
        "--out",
        str(tmp_path / "run"),
        "--sidid",
        str(hits),
        "--plan",
    ]
    with pytest.raises(SystemExit):
        survey.main([*args, "--interrupts"])
    assert survey.main([*args, "--interrupts", "--calls", "1"]) == 0
    with pytest.raises(ValueError, match="separate"):
        survey.main(args)
