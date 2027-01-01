"""Verify player-balanced sampling and real lift discovery on generated PSIDs."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import time

import pytest
from jennings_handler import triage

from sidlifter import (
    discovery,
    hvsc_batch,
    hvsc_errors,
    hvsc_replay,
    hvsc_discovery as survey,
    residue,
    runscope,
)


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


def test_checkpoint(tmp_path):
    """A failed digest stays visible and resuming a completed run never relifts it."""

    sid = tmp_path / "ok.sid"
    sid.write_bytes(residue.fuzz_psid("fuzz-loop-0"))
    catalog = survey.catalog(tmp_path, [(sid, ["player"])])
    catalog["files"]["bad"] = {"family": "other", "variants": [], "path": "missing.sid"}
    source = tmp_path / "catalog.json"
    source.write_text(json.dumps(catalog), encoding="utf-8")
    out = tmp_path / "out"
    args = [
        str(tmp_path),
        "--catalog",
        str(source),
        "--out",
        str(out),
        "--minimum",
        "2",
    ]
    assert hvsc_batch.main(args) == 1
    sid.unlink()
    assert hvsc_batch.main(args) == 1
    report = json.loads((out / "sample.json").read_text(encoding="utf-8"))
    assert report["lifted"] == 1 and report["represented"] == {"player": 1}
    assert report["selected"]["bad"]["error"] == "FileNotFoundError"
    rows = json.loads((out / "triage.json").read_text(encoding="utf-8"))
    assert rows and all(r["players"] == r["breadth"] == 1 for r in rows)
    with pytest.raises(SystemExit):
        hvsc_batch.main([*args, "--seed", "2"])


def test_a_number_of_tunes(tmp_path, capsys):
    """A run of so many tunes counts its failures, holds each song to the limit and lists
    the longest lifts first."""
    for i in range(3):
        name = f"fuzz-loop-{i}"
        (tmp_path / f"{i}.sid").write_bytes(residue.fuzz_psid(name))
    sids = sorted(tmp_path.glob("*.sid"))
    catalog = survey.catalog(tmp_path, [(p, [p.stem]) for p in sids])
    catalog["files"]["bad"] = {"family": "other", "variants": [], "path": "missing.sid"}
    source, out = tmp_path / "catalog.json", tmp_path / "out"
    source.write_text(json.dumps(catalog), encoding="utf-8")
    args = [str(tmp_path), "--catalog", str(source), "--out", str(out), "--jobs", "2"]
    args += ["--scope", "length", "--limit", "0.1", "--slowest", "2"]
    with pytest.raises(SystemExit):
        hvsc_batch.main([*args, "--tunes", "4", "--minimum", "4"])
    assert hvsc_batch.main([*args, "--tunes", "4"]) == 0
    report = json.loads((out / "sample.json").read_text(encoding="utf-8"))
    assert len(report["selected"]) == 4 and report["lifted"] == 3
    good = [r for r in report["selected"].values() if "failure" not in r]
    assert {tuple(r["scope"]["calls"]) for r in good} == {(6,)}
    rows = json.loads((out / "slowest.json").read_text(encoding="utf-8"))
    took = sorted((r["seconds"] for r in report["selected"].values()), reverse=True)
    assert [r["seconds"] for r in rows] == took[:2]
    assert "3 successful of 4 tunes" in capsys.readouterr().out


def test_measure_scope_and_errors(tmp_path):
    """Preserve a bounded lift and distinguish changed content from a failed scan."""
    sid = tmp_path / "tiny.sid"
    sid.write_bytes(residue.fuzz_psid("fuzz-loop-0"))
    key, row = survey.catalog(tmp_path, [(sid, ["player"])])["files"].popitem()
    scope = runscope.Asked(calls=4)
    result = hvsc_batch.measure(tmp_path, tmp_path / key, row, scope)
    assert result["scope"]["calls"] == [4]
    assert not result["interrupt"] and result["sites"] > 0
    sid.write_bytes(b"changed")
    error = hvsc_batch.measure(tmp_path, tmp_path / "changed", row, scope)
    assert error["stage"] == "hvsc_discovery.py.write"
    assert error["error"] == "ValueError"


def _spin(seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        pass


def test_timeout_stage(tmp_path, monkeypatch):
    """A lift killed by its limit is attributed to the function it was stuck in, also one
    a worker thread runs while its caller waits."""

    def lift(*_):
        with ThreadPoolExecutor(1) as pool:
            pool.submit(_spin, 2.5).result()

    monkeypatch.setattr(survey, "lift", lift)
    dest = tmp_path / "slow"
    result = hvsc_batch.measure(tmp_path, dest, {}, None)
    assert result["seconds"] >= 2.5
    row = {}
    job = (tmp_path, dest, row, None)
    hvsc_batch._record(job, None)  # pylint: disable=protected-access
    assert row["error"] == "timeout" and 1 <= row["sampled"] <= 2.5
    assert row["stage"] == f"{Path(__file__).name}._spin"
    (longest,) = hvsc_batch.slowest(tmp_path, {"slow": row, "none": {}}, 5)
    assert longest["seconds"] == row["sampled"] and longest["error"] == "timeout"
    assert longest["busiest"][0] == row["stage"] and longest["busiest"][1] > 0.5
    row = {}
    job = (tmp_path, tmp_path / "unsampled", row, None)
    hvsc_batch._record(job, None)  # pylint: disable=protected-access
    assert row["stage"] == "worker"


def two_songs():
    """A PSID whose init keeps the song number, which play toggles in its counter, adds the
    carry it is entered with to, and writes."""
    code = bytes.fromhex("8d1310 60 ee1410 ad1410 4d1310 6900 8d00d4 60 00 00")
    psid = bytearray(residue.fuzz_psid("fuzz-loop-0")[:0x7C])
    fields = (0, 0x1000, 0x1004, 2, 2)
    psid[8:18] = b"".join(x.to_bytes(2, "big") for x in fields)
    return bytes(psid) + (0x1000).to_bytes(2, "little") + code


def test_replay(tmp_path):
    """A saved lift replays its SID, each song over its own calls, and one whose C writes
    another value is caught."""
    sid = tmp_path / "tiny.sid"
    sid.write_bytes(two_songs())
    key, row = survey.catalog(tmp_path, [(sid, ["player"])])["files"].popitem()
    out = tmp_path / "out"
    asked = runscope.Asked(calls=(4, 3))
    row.update(hvsc_batch.measure(tmp_path, out / key, row, asked))
    sample = {"selected": {key: row, "bad": {"failure": "timeout"}}}
    (out / "sample.json").write_text(json.dumps(sample), encoding="utf-8")
    args = [str(tmp_path), str(out)]
    assert hvsc_replay.main(args) == 0
    rows = json.loads((out / "replay.json").read_text(encoding="utf-8"))
    assert rows.keys() == {key}
    assert [(x["song"], x["calls"]) for x in rows[key]["songs"]] == [(1, 4), (0, 3)]
    assert all(x["writes"] for x in rows[key]["songs"])
    source = out / key / "lift.c"
    text = source.read_text(encoding="utf-8")
    store = "*(volatile uint8_t *)a = v;"
    assert store in text

    def outcome(code):
        source.write_text(code, encoding="utf-8")
        return hvsc_replay.replay(tmp_path, out / key, row, 3000)["outcome"]

    assert outcome(text) == hvsc_replay.OK
    assert outcome(text.replace(store, store.replace("= v", "= v ^ 1"))) == (
        "writes differ"
    )
    assert outcome(text.replace(store, "trap(1);")).startswith("trap")
    assert outcome("int x = 0x - 1;").startswith("compile:")
    assert hvsc_replay.main(args) == 1
    path = out / key / "info.json"
    info = json.loads(path.read_text(encoding="utf-8"))
    info["headers"]["0"] = info["headers"]["1"]
    path.write_text(json.dumps(info), encoding="utf-8")
    assert outcome(text) == "writes differ"


@pytest.mark.parametrize("keys", [int, str], ids=["made", "loaded"])
def test_replay_names_the_trap(keys):
    """A trap has its guard's kind and its instruction's address, a runtime helper's its kind,
    whether the lift was just made or its info read back."""
    info = {
        "trap_info": {
            keys(3): {"kind": "path", "pc": 0x10A0, "guards": [{"at": 0x10A9}]}
        },
        "runtime_traps": {keys(0xFFFF): "unheld"},
    }
    assert hvsc_replay.trapped(info, 3) == {"outcome": "trap path", "at": "$10a9"}
    assert hvsc_replay.trapped(info, 0xFFFF) == {"outcome": "trap unheld"}
    assert hvsc_replay.trapped(info, 4) == {"outcome": "trap unknown"}


def test_replay_interrupt(tmp_path, monkeypatch):
    """An interrupt lift runs every song for the cycles recorded."""
    (tmp_path / "info.json").write_text(
        json.dumps({"cycles": {"10": 5, "2": 7}}), encoding="utf-8"
    )
    row = {"path": "a.sid", "interrupt": True}
    seen = []

    def measure(*args):
        seen.append(args[3])
        return {"events": 3}

    monkeypatch.setattr(hvsc_replay.irqrun, "measure", measure)
    got = hvsc_replay.replay(tmp_path, tmp_path, row, 1)
    assert got == {"outcome": hvsc_replay.OK, "writes": 3} and seen == [
        {"10": 5, "2": 7}
    ]
    stop = {"stage": "run", "cause": "run: x", "detail": "y"}
    monkeypatch.setattr(hvsc_replay.irqrun, "measure", lambda *_: stop)
    assert hvsc_replay.replay(tmp_path, tmp_path, row, 1)["outcome"] == "run: x"


def test_compiler_diagnostics(tmp_path):
    """Group malformed numerics across source positions and retain clean rechecks."""
    rows = {}
    for name, expr in (("a", "0x - 1"), ("b", "0x - 9"), ("c", "1")):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "lift.c").write_text(f"int x = {expr};", encoding="utf-8")
        rows[name] = {"error": "CalledProcessError", "family": "same"}
    (tmp_path / "sample.json").write_text(
        json.dumps({"selected": rows}), encoding="utf-8"
    )
    assert hvsc_errors.main([str(tmp_path)]) == 0
    bad, good = json.loads((tmp_path / "diagnostics.json").read_text(encoding="utf-8"))
    assert bad["rule"] == "err_invalid_suffix_constant"
    assert bad["players"] == 1 and bad["targets"] == 2
    assert good["rule"] == "not-reproduced"
