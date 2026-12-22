"""Shadow rounds must conserve sample identity and explain blocked gains."""

import json

import pytest

import hvsc_discovery
import liftstudy
import residue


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
    liftstudy.main([str(root), str(root), "--json", str(out)])
    report = liftstudy.read(out)
    assert not report["rounds"][0]["delta"]
    assert report["scores"][0]["curated"]["metrics"]["a:prg"] == 1024
    data["lifted"] = 0
    (root / "sample.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete"):
        liftstudy.manifest(root)
