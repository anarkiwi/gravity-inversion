"""Exercise cohort selection, validation tiers and reporting with invented C."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sidlifter import mos
from sidlifter.recovery import benchmark, c64run, objects, pipeline

HEADER = "#include <stdint.h>\nextern uint8_t notes[8], sink;\n"
LIFT = """#include "lift.h"
void cgen_play(uint8_t v1) {
  uint8_t v2 = notes[v1];
  sink = v2 + 1;
}
"""
PLAYER = """#include "lift.h"
#include "driver.h"
void tune_init(uint8_t song) { *(volatile uint8_t *)0xD418 = 15 + song; }
void tune_play(void) {
  static uint8_t beat;
  BODY
}
"""
BEAT = "*(volatile uint8_t *)0xD400 = beat++;"


def case(root, key, source=LIFT, status=None):
    """Write one lift pair, optionally with its lifter status."""
    folder = root / key
    folder.mkdir(parents=True)
    (folder / "lift.c").write_text(source, encoding="ascii")
    (folder / "lift.h").write_text(HEADER, encoding="ascii")
    if status:
        (folder / "status.json").write_text(json.dumps(status), encoding="ascii")
    return folder / "lift.c"


def player(root, key, body):
    """A linkable program whose play call runs `body`."""
    return case(root, key, PLAYER.replace("BODY", body))


def test_cohorts(tmp_path, monkeypatch, capsys):
    """Prefer the first root, isolate each lift and resume from stored results."""
    first, second, output = (tmp_path / name for name in ("label", "run", "out"))
    case(first, "shared", status={"interrupt": True, "scope": {"calls": [7, 9]}})
    case(second, "shared", LIFT.replace("+ 1", "+ 2"))
    case(second, "plain")
    case(second, "broken", "void cgen_play(void) { return 1 }\n")
    case(second, "skipped")
    (second / "empty").mkdir()
    selected = {key: {"family": "invented"} for key in ("shared", "plain", "broken")}
    selected["empty"] = {}
    (second / "sample.json").write_text(json.dumps({"selected": selected}))
    rows = benchmark.run([first, second], output, jobs=2, mos=False)
    assert set(rows) == {"shared", "plain", "broken"}
    assert rows["shared"]["interrupt"] and rows["shared"]["calls"] == 7
    assert not rows["plain"]["interrupt"] and rows["plain"]["calls"] == benchmark.CALLS
    assert rows["plain"]["tier"] == "identical" and rows["plain"]["changed"]
    assert rows["broken"]["tier"] == "uncompilable"
    assert "+ 1" in (output / "shared" / "lift.c").read_text(encoding="ascii")
    summary = json.loads((output / "summary.json").read_bytes())
    assert summary["tiers"] == {"identical": 2, "uncompilable": 1}
    totals = summary["totals"]
    assert totals["overall"]["before"]["opaque-name"] == 4
    assert totals["overall"]["after"]["opaque-name"] == 0
    assert totals["interrupt"]["before"]["opaque-name"] == 2
    assert totals["play"]["before"]["statements"] == 2
    assert totals["overall"]["baseline"] == totals["overall"]["before"]
    assert "lines" in totals["overall"]["rises_over_before"] or (
        totals["overall"]["after"]["lines"] == totals["overall"]["before"]["lines"]
    )
    assert "2 lifts, 2 changed" not in capsys.readouterr().out

    def unexpected(*_):
        raise AssertionError("stored results must be reused")

    monkeypatch.setattr(benchmark, "isolated", unexpected)
    again = benchmark.run([first, second], output, mos=False, baseline=output)
    assert again == rows
    partial = benchmark.run(
        [first, second], tmp_path / "new", mos=False, stored_only=True
    )
    assert not partial


def test_attribution():
    """Group what stays unnamed by declaration kind and name shape."""
    source = """#include "lift.h"
#define K_1F 3
static uint8_t f12(uint8_t v3) { return v3 + K_1F; }
void cgen_play(uint8_t v3) {
  uint8_t v7 = S_10AF[v3];
L4:
  if (f12(v7)) { goto L4; }
}
"""
    names = {"v3", "v7", "f12", "K_1F", "S_10AF", "L4"}
    found = benchmark.kinds(source, "#define O1_2 7\n", names | {"O1_2"})
    assert found["v3"] == {"parameter": 2} and found["v7"] == {"local": 1}
    assert found["f12"] == {"function": 1} and found["L4"] == {"label": 1}
    assert found["K_1F"] == {"macro": 1} and found["O1_2"] == {"macro": 1}
    assert found["S_10AF"] == {"file-scope": 1}
    shapes = {
        name: benchmark.pattern(name) for name in names | {"V1_f1A", "state_a1_ff"}
    }
    assert shapes["v3"] == shapes["v7"] == "vN" and shapes["S_10AF"] == "S_N"
    assert shapes["V1_f1A"] == "VN_fN" and shapes["K_1F"] == "K_N"
    assert shapes["state_a1_ff"] == "state_aN_N" and shapes["L4"] == "LN"
    row = {
        "family": "invented",
        "tier": "identical",
        "residual": {"opaque-name": found, "raw-memory": {"B2": 5}},
    }
    table = benchmark.attribution({"one": row, "two": row})
    assert table[0] == {
        "class": "raw-memory",
        "declared": "array",
        "pattern": "BN",
        "sites": 10,
        "bindings": 2,
        "lifts": 2,
        "families": 1,
    }
    params = next(entry for entry in table if entry["declared"] == "parameter")
    assert params["sites"] == 2 and params["bindings"] == 4


def test_crash_is_recorded(tmp_path, monkeypatch):
    """Keep the exception type and recovery site beside the input's metrics."""
    path = case(tmp_path / "in", "one")
    output = tmp_path / "out" / "one" / "lift.c"

    def fail(*_, **__):
        return pipeline.chain("", "", "lift.h", None)[9]

    monkeypatch.setattr(benchmark, "recover", fail)
    benchmark.one(path, output, False, (3, None), [])
    row = json.loads(output.with_name("result.json").read_bytes())
    assert row["crash"]["type"] == "IndexError"
    assert row["crash"]["site"].startswith("test_benchmark.py") is False
    assert row["original"]["before"]["opaque-name"] == 2
    assert benchmark.tier(row) == "crashed"
    missing = benchmark.isolated(tmp_path / "absent.c", tmp_path / "x" / "lift.c", [])
    assert missing["crash"]["type"] == "FileNotFoundError"
    refused = benchmark.isolated(path, tmp_path / "z" / "lift.c", ["--unknown"])
    assert refused["crash"] == {
        "type": "exit 2",
        "site": "interpreter",
        "message": refused["crash"]["message"],
    }
    monkeypatch.setattr(benchmark, "TIMEOUT", 0)
    late = benchmark.isolated(path, tmp_path / "y" / "lift.c", ["--no-mos"])
    assert late["crash"]["type"] == "TimeoutExpired"


def test_stage_fallback(tmp_path, monkeypatch):
    """A refused result is rebuilt keeping only the stages that are accepted."""
    path = case(tmp_path, "one")

    def stage(tag):
        def rewrite(source, header):
            return source + f"/* {tag} */\n", header, {"tag": tag}

        return SimpleNamespace(__name__=f"recovery.{tag}", rewrite=rewrite)

    monkeypatch.setattr(
        pipeline, "PASSES", (stage("good"), stage("bad"), stage("fine"))
    )
    seen = []

    def accept(source, _):
        seen.append(source)
        return "bad" not in source

    source, _, stats = pipeline.recover(path, accept=accept)
    assert "good" in source and "fine" in source and "bad" not in source
    assert stats["rejected"] == ["bad"] and "bad" not in stats
    assert stats["fine"] == {"tag": "fine"} and stats["mode"] == "none"
    assert len(seen) == 4
    source, _, stats = pipeline.recover(path)
    assert "bad" in source and not stats["rejected"]


def test_c64_tiers(tmp_path):
    """Accept a different program only if it writes the same and costs no more."""
    original = player(tmp_path, "original", BEAT)
    accept = benchmark.Validator(original, True, (4, None))
    header = HEADER

    def candidate(body):
        return PLAYER.replace("BODY", body)

    assert accept(candidate(BEAT + " /* same */"), header) and not accept.reading
    assert not accept(candidate("*(volatile uint8_t *)0xD400 = ++beat;"), header)
    assert accept.reasons[0] == "writes differ at call 1"
    slow = "for (volatile uint8_t i = 0; i < 9; i++) {} " + BEAT
    assert not accept(candidate(slow), header)
    assert {"bytes rose", "cycles rose", "peak rose"} <= set(accept.reasons)
    assert not accept(candidate("undefined_function();"), header)
    assert accept.reasons[-1].startswith("compile: ")
    assert accept.reading is None
    row = benchmark.original(original, True, (4, None), [tmp_path / "cache.json"])
    assert row["c64"]["calls"] == 4 and row["c64"]["events"] == 5
    assert row["c64"]["cycles"] >= 4 * row["c64"]["peak"] > 0
    assert (
        benchmark.original(original, True, (4, None), [tmp_path / "cache.json"]) == row
    )
    padded = player(tmp_path, "padded", BEAT.replace("beat++", "beat++ + (beat & 0)"))
    wide = benchmark.Validator(padded, True, (4, None))
    wide.accepted = b""
    assert wide(candidate(BEAT), header)
    assert wide.reading["digest"] == row["c64"]["digest"]


def test_c64_failures(tmp_path):
    """Classify what stops a lift from linking or from finishing its calls."""
    trapping = player(tmp_path, "trap", "if (beat++ == 2) { trap(5); }")
    stop = c64run.measure(trapping, tmp_path, 6)
    assert stop["cause"] == "run: trap" and stop["trap"] == 5
    assert stop["detail"].startswith("call 4: jam")
    (trapping.with_name("info.json")).write_text('{"traps": {"5": ["deopt", 1]}}')
    row = benchmark.original(trapping, True, (6, None), [tmp_path / "trap.json"])
    assert row["c64"]["cause"] == "run: trap (deopt)"
    assert benchmark.tier({"original": row, "identical": True}) == "unrunnable"
    unlinked = case(tmp_path, "step")
    assert c64run.measure(unlinked, tmp_path, 1)["cause"].startswith("link: undefined")
    hung = player(tmp_path, "hung", "for (;;) {}")
    assert c64run.measure(hung, tmp_path, 1)["cause"] == "run: cycles"
    summary = benchmark.summarize(
        {
            "trap": {
                "original": row,
                "tier": "unrunnable",
                "interrupt": False,
                "family": None,
                "residual": row["residual"],
            }
        }
    )
    assert summary["unrunnable"] == {
        "run: trap (deopt)": {"lifts": 1, "example": "trap"}
    }
    assert summary["runs"] == {"run": 1} and not summary["performance"]["reading"]


def test_target_command(tmp_path, monkeypatch):
    """Compile stdin against the source directory with a fixed module name."""
    path = tmp_path / "sample.c"
    path.write_bytes(b"int x;")

    def build(args, **kwargs):
        assert args[:3] == mos.command("-fno-lto")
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
