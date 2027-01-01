"""Matched retry plans must rerun both arms, including opposite successes."""

import json
from pathlib import Path
import subprocess

import pytest

from sidlifter import studyretry


def test_retry(tmp_path, monkeypatch):
    """Inspect the actual command arguments and reject substitution of a different stack."""
    args = [str(tmp_path), "--out", str(tmp_path / "result"), "--jobs", "3"]
    configs = []
    for key in ("a", "b"):
        path = tmp_path / key
        path.mkdir()
        args.extend(["--arm", str(path), key])
        rows = {k: {"family": k, "variants": [], "path": k + ".sid"} for k in "abc"}
        rows[key]["failure"] = "timeout"
        run = {
            "selected": rows,
            "scope": None,
            "calls": 100,
            "lifter": key,
            "stages": "detected",
        }
        configs.append(run)
        (path / "sample.json").write_text(json.dumps(run), encoding="utf-8")
    seen = []

    def invoke(cmd, check):
        assert not check
        dest = tmp_path / "result" / Path(cmd[cmd.index("--out") + 1]).name
        dest.mkdir()
        sample = {
            "selected": {"a": {}, "b": {}},
            "lifter": configs[len(seen)]["lifter"],
            "lifted": 2,
        }
        (dest / "sample.json").write_text(json.dumps(sample), encoding="utf-8")
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(studyretry.subprocess, "run", invoke)
    studyretry.main(args)
    assert len(seen) == 2
    assert all(
        cmd[cmd.index("--jobs") + 1] == "3" and cmd[-2:] == ["--calls", "100"]
        for cmd in seen
    )
    plan = json.loads((tmp_path / "result/catalog.json").read_text(encoding="utf-8"))
    assert set(plan["files"]) == {"a", "b"}
    assert all("failure" not in row for row in plan["files"].values())
    configs[1]["calls"] = 50
    with pytest.raises(ValueError, match="scope"):
        studyretry.catalog(configs)
    with pytest.raises(ValueError, match="no timeouts"):
        studyretry.catalog([{"selected": {}, "calls": None, "scope": None}])
