"""Ledger decisions and native evidence for archived lift experiments."""

from copy import deepcopy
import json

import pytest
from stoneburner import Ledger, bundle as write_bundle

from sidlifter import (
    liftbundle,
    liftplan,
    liftrepair,
    liftstudy,
)


@pytest.fixture(name="report")
def fixture_report():
    """Two correlated tunes and an alternative that improves only one."""
    manifest = {
        "lifter": "stack",
        "selected": {k: {"family": "player", "variants": []} for k in "ab"},
        "stages": "none",
        "lifted": 2,
        "timeout": 20,
        "scope": None,
        "calls": 10,
    }
    row = {
        "metrics": {
            **dict.fromkeys(liftbundle.REQUIRED, 0),
            "lines": 10,
            "replay_failure": 0,
        },
        "sites": {},
        "scope": ["calls", [10]],
        "replay": {"status": "ok", "song": 0, "calls": 10},
    }
    scores = {key: deepcopy(row) for key in "ab"}
    trial = deepcopy(scores)
    trial["a"]["metrics"]["lines"] = 6
    return {
        "leader": 1,
        "replay_calls": 10,
        "manifests": [manifest, dict(deepcopy(manifest), stages="detected")],
        "scores": [scores, trial],
        "rounds": [
            {
                "base": 0,
                "arm": 1,
                "stages": {"a": {"first": "S2", "edges": [{"edge": [2, 3]}]}},
            }
        ],
    }


def archive(report, root):
    """Exercise the same bundle checks and SQLite imports as the CLI."""
    liftbundle.archive(report, root, 4)
    return liftstudy.read(root / "summary.json")


def test_direct(tmp_path, report, capsys):
    """A gain against the reference can be a loss against the rolling leader."""
    report["manifests"].append(dict(report["manifests"][1], lifter="third"))
    challenger = deepcopy(report["scores"][0])
    challenger["a"]["metrics"]["lines"] = 8
    report["scores"].append(challenger)
    path = tmp_path / "native.json"
    path.write_text(json.dumps(report), encoding="utf8")
    out = tmp_path / "archive"
    liftbundle.main([str(path), str(out), "--budget", "2"])
    view = liftstudy.read(out / "summary.json")
    assert capsys.readouterr().out.strip() == view["study"]
    assert liftstudy.read(out / "1/plan.json")["units"] == ["player"]
    _, first, second = view["arms_by_index"]
    assert set(view["nominations"]) == {first, second}
    assert view["frontier"] == [first]
    assert set(view["verdict_frontier"]) == {first, second}
    with Ledger(out / "study.sqlite") as store:
        result = store.explain(view["study"], first, coordinate=("a", "lines"))
        assert result["row"]["delta"] == 4
        assert result["witnesses"]["/native/stages/a/edges"] == [{"edge": [2, 3]}]
        other = store.explain(view["study"], second, coordinate=("a", "lines"))
        assert (
            other["row"]["delta"] == 2
            and "/native/stages/a/edges" not in other["witnesses"]
        )


@pytest.mark.parametrize(
    "reason,decision", [("timeout", "incomplete"), ("refusal", "blocked")]
)
def test_missing(tmp_path, report, reason, decision):
    """No quality gain is assigned to a missing lift."""
    report["manifests"][1]["selected"]["b"]["failure"] = reason
    report["manifests"][1]["lifted"] = 1
    del report["scores"][1]["b"]
    root = tmp_path / "archive"
    view = archive(report, root)
    arm = view["arms"][view["arms_by_index"][1]]
    assert arm["decision"] == decision
    rows = liftstudy.read(root / "1/comparison.json")["coordinates"]
    metrics = {r["key"]: r for r in rows if r["group"] == "b"}
    assert "delta" not in metrics["lines"]
    if reason == "timeout":
        assert not arm["losses"] and ["b", "lifted"] in arm["unknown"]
    else:
        assert (
            metrics["lifted"]["delta"] == -1
            and metrics["lines"]["verdict"] == "neutral"
        )
        assert not view["frontier"] and len(view["verdict_frontier"]) == 2


def test_replay(tmp_path, report):
    """Even the same trap in both arms disqualifies the candidate."""
    for scores in report["scores"]:
        scores["a"]["replay"] = {"status": "trap", "song": 0, "trap": 7, "frame": 1}
        scores["a"]["metrics"]["replay_failure"] = 1
    root = tmp_path / "archive"
    view = archive(report, root)
    arm = view["arms_by_index"][1]
    assert view["arms"][arm]["decision"] == "quarantine"
    with Ledger(root / "study.sqlite") as store:
        result = store.explain(view["study"], arm, gate="replay")
        assert result["witnesses"]["/native/scores/1/a/replay"]["trap"] == 7


def test_legacy(tmp_path, report):
    """Historical scores can be studied but lack evidence to qualify."""
    del report["replay_calls"]
    for manifest, scores in zip(report["manifests"], report["scores"]):
        del manifest["timeout"]
        for row in scores.values():
            del row["replay"], row["metrics"]["replay_failure"]
    view = archive(report, tmp_path / "archive")
    arm = view["arms"][view["arms_by_index"][1]]
    assert arm["gates"] == {"limits": "untested", "replay": "untested"}
    assert not view["nominations"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["scores"][0].clear(),
        lambda d: d["manifests"][1].update(timeout=10),
        lambda d: d["manifests"][1].update(stages="none"),
        lambda d: d["scores"][1]["a"]["metrics"].pop("traps"),
        lambda d: d["scores"][1]["a"]["replay"].update(song=2),
        lambda d: d["scores"][1]["a"]["replay"].update(status="trap"),
        lambda d: d.update(replay_calls=None),
        lambda d: d.update(replay_calls=-1),
        lambda d: d["scores"].pop(),
    ],
)
def test_reject(tmp_path, report, change):
    """Refuse inconsistencies before starting a ledger."""
    change(report)
    with pytest.raises(ValueError):
        archive(report, tmp_path / "archive")
    assert not (tmp_path / "archive/study.sqlite").exists()


def test_curated(report, tmp_path):
    """Fixed-point curated costs survive the ledger's exact verification."""
    for arm, cost in zip(report["scores"], (1.0002, 1.0003)):
        arm["curated"] = {"scope": None, "metrics": {"driver:lift": cost}, "sites": {}}
    root = tmp_path / "archive"
    view = archive(report, root)
    arm = view["arms"][view["arms_by_index"][1]]
    assert arm["losses"] == [["curated", "driver:lift"]]
    assert liftstudy.read(root / "1/evidence.json")["measurements"]["curated"][
        "driver:lift"
    ] == [10002, 10003]
    report["scores"][1]["curated"]["metrics"]["driver:lift"] = 1.00031
    with pytest.raises(ValueError, match="precision"):
        archive(report, tmp_path / "invalid")


def test_campaign(tmp_path, report, capsys):
    """Reserve one evaluation and spend exactly one independent confirmation."""
    sample = tmp_path / "sample.json"
    native = tmp_path / "report.json"

    def prepare(name, *flags):
        plan = tmp_path / (name + ".json")
        sample.write_text(json.dumps(report["manifests"][0]), encoding="utf8")
        liftplan.main([str(sample), str(plan), "--calls", "10", *flags])
        return plan, capsys.readouterr().out.strip()

    def bundle(plan, name):
        native.write_text(json.dumps(report), encoding="utf8")
        path = tmp_path / name
        liftbundle.main([str(native), str(path), "--plan", str(plan)])
        return path

    with Ledger(tmp_path / "campaign.sqlite") as ledger:
        plan, base = prepare("dev")
        study = ledger.register(plan, base)
        sample.write_text(json.dumps(report["manifests"][1]), encoding="utf8")
        liftplan.main([str(sample)])
        arm = capsys.readouterr().out.strip()
        proposals = [{"arm": arm, "source": "explore"}]
        lease = ledger.ask(study, proposals)
        assert lease["baseline"] == base and ledger.ask(study, proposals) is None
        for manifest in report["manifests"]:
            manifest["timeout"] = 30
        with pytest.raises(SystemExit):
            bundle(plan, "drift")
        for manifest in report["manifests"]:
            manifest["timeout"] = 20
        ledger.ingest(bundle(plan, "pair"), lease["token"])
        assert arm in ledger.show(study)["nominations"]
        report["rounds"] = []
        for manifest, scores in zip(report["manifests"], report["scores"]):
            manifest["selected"] = {"c": {"family": "independent", "variants": []}}
            manifest["lifted"] = 1
            scores["c"] = scores.pop("a")
            del scores["b"]
        sealed, _ = prepare("sealed", "--confirmation")
        ledger.lock(study, arm, "lines", sealed)
        pair = bundle(sealed, "confirmation")
        assert ledger.confirm(pair)["outcome"] == "recommend"
        with pytest.raises(ValueError, match="unused confirmation"):
            ledger.confirm(pair)


def fail_replay(scores, key):
    """Record a concrete failing case."""
    scores[key]["metrics"]["replay_failure"] = 1
    scores[key]["replay"].update(status="trap", trap=1)


@pytest.mark.parametrize("sacrifice", [False, True])
def test_repair(report, tmp_path, capsys, sacrifice):
    """Restore a regression and measure whether the parent's gain survives."""
    fail_replay(report["scores"][0], "b")
    fail_replay(report["scores"][1], "a")
    root = tmp_path / "archive"
    study = liftbundle.archive(report, root, 2)
    parent = liftbundle.identity(report["manifests"][1])
    report["manifests"][1]["lifter"] = "repair"
    child = liftbundle.identity(report["manifests"][1])
    option = {
        "arm": child,
        "parent": parent,
        "intervention": "dispatch",
        "targets": ["a"],
    }
    path = tmp_path / "options.json"
    path.write_text(json.dumps([option]), encoding="utf8")
    args = [str(root / "study.sqlite"), study]
    liftrepair.main([*args, "--options", str(path)])
    lease = json.loads(capsys.readouterr().out)["lease"]
    assert lease["proposal"]["preserve"] == ["b"]
    with Ledger(root / "study.sqlite") as ledger:
        with pytest.raises(ValueError, match="active lease"):
            liftrepair.schedule(ledger, study, [option], 60)
        report["scores"][1]["a"] = deepcopy(report["scores"][0]["a"])
        if sacrifice:
            fail_replay(report["scores"][1], "b")
        bundle = tmp_path / "fix"
        with pytest.raises(ValueError, match="lease"):
            liftbundle.export(
                report, 1, ledger.plan(study), bundle, dict(lease, study="other")
            )
        native = tmp_path / "native.json"
        native.write_text(json.dumps(report), encoding="utf8")
        path.write_text(json.dumps(lease), encoding="utf8")
        liftbundle.main(
            [
                str(native),
                str(bundle),
                "--plan",
                str(root / "1/plan.json"),
                "--lease",
                str(path),
            ]
        )
        saved = liftstudy.read(bundle / "evidence.json")["native"]
        assert saved["proposal"] == lease["proposal"] and "token" not in saved
        ledger.ingest(bundle, lease["token"])
    liftrepair.main(args)
    result = json.loads(capsys.readouterr().out)
    assert result["stop"] == "budget"
    entry = result["history"][child]
    assert entry["restored"] == ["a"] and entry["progress"] != sacrifice
    assert entry["sacrificed"] == (["b"] if sacrifice else [])


def test_censored_repair(report, tmp_path):
    """A timeout cannot be credited as a loss or a repair."""
    report["manifests"][1]["selected"]["b"]["failure"] = "timeout"
    report["manifests"][1]["lifted"] -= 1
    del report["scores"][1]["b"]
    study = liftbundle.archive(report, tmp_path / "archive", 2)
    with (
        Ledger(tmp_path / "archive/study.sqlite") as ledger,
        pytest.raises(ValueError, match="complete lift"),
    ):
        liftrepair.schedule(ledger, study, [], 60)


def test_invalid_attempt(report, tmp_path):
    """An invalid dispatch consumes budget without adding a replay observation."""
    fail_replay(report["scores"][1], "a")
    root = tmp_path / "archive"
    study = liftbundle.archive(report, root, 2)
    parent = liftbundle.identity(report["manifests"][1])
    with Ledger(root / "study.sqlite") as ledger:
        write_bundle(
            root / "failed",
            ledger.plan(study),
            liftbundle.identity(report["manifests"][0]),
            "failed",
            [],
            [],
            {"error": "interrupted replay"},
            status="invalid",
        )
        ledger.ingest(root / "failed")
        result = liftrepair.schedule(ledger, study, [], 60)
    assert result["stop"] == "budget"
    assert result["unresolved"] == {parent: ["a"]}
