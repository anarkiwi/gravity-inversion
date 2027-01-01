"""Shadow rounds must conserve sample identity and explain blocked gains."""

import json

import pytest

from sidlifter import (
    hvsc_discovery,
    liftstudy,
    residue,
)


def arm(**metrics):
    """One paired successful tune."""
    return {"sid": {"metrics": metrics, "sites": {}, "scope": "forever"}}


def test_rounds(tmp_path):
    """Measure against the promoted arm and keep only joint blockers."""
    runs = [
        arm(lines=10, traps=3),
        arm(lines=8, traps=3),
        arm(lines=9, traps=2, goto=2),
        arm(lines=11, traps=1),
        {},
    ]
    result = liftstudy.study([tmp_path] * len(runs), runs)
    assert result["leader"] == 1
    assert liftstudy.priorities(result["conflicts"], {"sid": {"family": "F"}}) == [
        {"gain": "traps", "cost": "lines", "families": 1, "witnesses": {"F": ["sid"]}}
    ]
    assert result["rounds"][1]["delta"]["sid"]["lines"] == 1
    assert result["rounds"][-1]["delta"] == {"sid": {"failure": 1}}
    assert result["conflicts"] == [
        {
            "arms": (2, 3),
            "gains": [("sid", "traps")],
            "common_costs": [("sid", "lines")],
        }
    ]
    runs.append(arm(lines=8, traps=1))
    resolved = liftstudy.study([tmp_path] * len(runs), runs)
    assert resolved["leader"] == 5 and not resolved["conflicts"]


def test_incompatible():
    """A missing gate or a shorter certification cannot improve a score."""
    with pytest.raises(ValueError, match="different lift metrics"):
        liftstudy.compare(arm(overruns=0), arm())
    a, b = arm(), arm()
    b["sid"]["scope"] = "length"
    with pytest.raises(ValueError, match="scope"):
        liftstudy.compare(a, b)
    a["curated"] = a["sid"]
    with pytest.raises(ValueError, match="coverage"):
        liftstudy.compare(a, b)
    b["curated"] = arm(lines=1)["sid"]
    with pytest.raises(ValueError, match="metrics"):
        liftstudy.compare(a, b)


def test_campaign(tmp_path):
    """Exercise real certification, rescoring, attribution and gate pairing."""
    (tmp_path / "song.sid").write_bytes(residue.fuzz_psid("fuzz-loop-0"))
    root = tmp_path / "run"
    args = [str(tmp_path), "--out", str(root), "--sample", "1", "--stages"]
    assert hvsc_discovery.main(args) == 0
    data = liftstudy.manifest(root)
    (key,) = data["selected"]
    score = liftstudy.inspect(root / key)
    name = next(iter(score["sites"]))
    run = root, {key: score}
    evidence = liftstudy.attribution(run, run, {key: {name: 1}})
    assert evidence[key][name]["group"]["example"]["target"] == key
    gate = root / "gates.json"
    gate.write_text(
        json.dumps({"metrics": {"a:prg": 1024}, "lifter": data["lifter"]}),
        encoding="utf-8",
    )
    out = tmp_path / "report.json"
    liftstudy.main(
        [
            str(root),
            str(root),
            "--replay",
            str(tmp_path),
            "--calls",
            "2",
            "--json",
            str(out),
        ]
    )
    report = liftstudy.read(out)
    assert not report["rounds"][0]["delta"]
    assert report["scores"][0][key]["replay"]["status"] == "ok"
    assert report["scores"][0]["curated"]["metrics"]["a:prg"] == 1024
    data["lifted"] = 0
    (root / "sample.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete"):
        liftstudy.manifest(root)


def test_inconclusive(tmp_path):
    """Timeout is missing evidence. An unmatched replay error blocks advancement."""
    paths = [tmp_path] * 2
    base = arm(lines=4)
    trial = arm(lines=3)
    base["slow"] = base["sid"]
    r = liftstudy.study(paths, [base, trial], [set(), {"slow"}])
    assert r["rounds"][0]["timeouts"] == ["slow"]
    assert not r["rounds"][0]["costs"] and not r["conflicts"] and r["leader"] == 0
    trial["slow"] = arm(replay_failure=1)["sid"]
    r = liftstudy.study(paths, [{}, trial])
    assert r["rounds"][0]["replay_failures"] == ["slow"] and r["leader"] == 0


def test_overlay(tmp_path):
    """Retry the original success as well and preserve both old observations."""
    runs = []
    row = {"variants": [], "family": "one"}
    for i in range(2):
        root = tmp_path / str(i)
        root.mkdir()
        run = {
            "jobs": 2,
            "timeout": 30,
            "calls": None,
            "scope": None,
            "selected": {"t": row},
            "lifter": str(i),
            "lifted": 1,
        }
        (root / "sample.json").write_text(json.dumps(run), encoding="utf-8")
        original = row if i else {**row, "failure": "timeout"}
        runs.append({**run, "selected": {"t": original, "u": row}})
    liftstudy.matched(["a", "b"], runs, tmp_path)
    assert runs[0]["retried"]["t"]["failure"] == "timeout"
    assert runs[0]["lifted"] == 2 and not liftstudy.censored(runs[0])
    assert liftstudy.location(tmp_path, runs[1], "t") == tmp_path / "1/t"
    assert liftstudy.location(tmp_path, runs[1], "u") == tmp_path / "u"
