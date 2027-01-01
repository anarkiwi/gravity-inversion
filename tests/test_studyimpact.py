"""Paired family summaries preserve dissent, losses and absent census classes."""

import json

import pytest

from sidlifter import studyimpact


def test_family_impact(tmp_path, capsys):
    """A popular family with opposing changes cannot conceal a lost replay."""

    def score(count, status="ok"):
        return {
            "metrics": {"locals": count},
            "sites": {"split-word/one-array": count} if count else {},
            "replay": {"status": status},
        }

    selected = {k: {"family": k[0]} for k in ("a1", "a2", "b", "c", "d", "e")}
    base = {k: score(1) for k in selected if k != "d"}
    trial = {
        "a1": score(0),
        "a2": score(2),
        "b": score(0),
        "c": score(8, "trap"),
        "d": score(0),
        "e": score(2),
    }
    path = tmp_path / "study.json"
    report = {"manifests": [{"selected": selected}], "scores": [base, trial]}
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(SystemExit):
        studyimpact.main([str(path)])
    report["replay_calls"] = 100
    path.write_text(json.dumps(report), encoding="utf-8")
    studyimpact.main([str(path)])
    (result,) = json.loads(capsys.readouterr().out)
    assert result["lost"] == ["c"] and result["gained"] == ["d"]
    assert result["paired"] == 4 and result["families"] == 3
    assert (
        result["metrics"]["locals"]
        == result["sites"]["split-word/one-array"]
        == {"before": 4, "after": 4, "mixed": ["a"], "higher": ["e"], "lower": ["b"]}
    )
