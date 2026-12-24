"""Exercise compiler comparisons and census reporting with invented C."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from recovery import benchmark, objects


def sample(root):
    """Create two independent translation units."""
    selected = {"steady": {"family": "control"}, "altered": {"family": "variant"}}
    (root / "sample.json").write_text(
        json.dumps({"selected": selected}), encoding="ascii"
    )
    for key in selected:
        folder = root / key
        folder.mkdir()
        (folder / "lift.h").write_text("#define VALUE 4\n", encoding="ascii")
        (folder / "lift.c").write_text(
            '#include "lift.h"\nint read_value(void){return VALUE;}\n', encoding="ascii"
        )


def replacement(path, verify_views):
    """Only change the header to test how preprocessing affects the objects."""
    assert verify_views
    value = 7 if path.parent.name == "altered" else 4
    return (
        path.read_text(encoding="ascii"),
        f"#define VALUE {value}\n",
        {"mode": "synthetic"},
    )


def test_cli(tmp_path, monkeypatch, capsys):
    """Keep differences in the report and include unchanged controls."""
    sample(tmp_path)
    output = tmp_path / "report"
    monkeypatch.setattr(benchmark, "recover", replacement)
    monkeypatch.setattr(sys, "argv", ["benchmark", str(tmp_path), str(output)])
    calls = []

    def compile_pair(path, target):
        calls.append((path.parent.name, target))
        if target:
            return path.with_suffix(".h").read_bytes()
        return objects.object_bytes(path, target)

    monkeypatch.setattr(benchmark, "object_bytes", compile_pair)
    benchmark.main()
    results = json.loads((output / "results.json").read_bytes())
    assert len(calls) == 8
    assert results["steady"]["host"] and results["steady"]["mos"]
    assert not results["steady"]["changed"]
    row = results["altered"]
    assert row["family"] == "variant" and row["stats"]["mode"] == "synthetic"
    assert row["changed"] and not row["host"] and not row["mos"]
    assert row["before"]["statements"] > 0
    assert row["before"]["opacity"] == row["after"]["opacity"]
    assert "mos 1 different objects altered" in capsys.readouterr().out


def test_target_command(tmp_path, monkeypatch):
    """Compile stdin against the source directory with a fixed module name."""
    path = tmp_path / "sample.c"
    path.write_bytes(b"int x;")

    def build(args, **kwargs):
        assert args[:3] == ["mos-c64-clang", "-Os", "-fno-lto"]
        assert args[args.index("-I") + 1] == path.parent
        assert objects.C64 in args
        assert args[args.index("-c") + 1] == "-"
        assert kwargs == {"input": b"int x;", "check": True}
        Path(args[args.index("-o") + 1]).write_bytes(b"target")

    monkeypatch.setattr(objects, "subprocess", SimpleNamespace(run=build))
    assert objects.object_bytes(path, True) == b"target"


def test_bad_paths(tmp_path):
    """Reject aliased output and path traversal in case names."""
    (tmp_path / "sample.json").write_bytes(b'{"selected":{"../outside":{}}}')
    with pytest.raises(ValueError, match="separate"):
        benchmark.run(tmp_path, tmp_path)
    with pytest.raises(ValueError, match="Invalid case"):
        benchmark.run(tmp_path, tmp_path / "results")
