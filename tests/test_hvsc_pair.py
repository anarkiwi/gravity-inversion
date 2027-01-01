"""Verify the paired sweep: device loads, outcomes, the lone rerun and two real stacks."""

import json
import sqlite3
from types import SimpleNamespace

import pytest
from pypsid import write_psid

from sidlifter import (
    hvsc_discovery as survey,
    hvsc_pair as pair,
    hvsc_pairstage as stage,
)

STORE = "*(volatile uint8_t *)a = v;"
#: A stack whose lifts store another value than the original's.
WRONG = f"""import importlib.util
import sidlifter
from pathlib import Path
at = next(p for p in map(Path, sidlifter.__path__) if (p / "hvsc_pairstage.py").is_file())
spec = importlib.util.spec_from_file_location("real_discovery", at / "hvsc_discovery.py")
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)
sample, failure = real.sample, real.failure
def write(root, dest, row, scope):
    info = real.write(root, dest, row, scope)
    c = dest / "lift.c"
    text = c.read_text()
    assert {STORE!r} in text
    c.write_text(text.replace({STORE!r}, {STORE.replace("= v", "= v ^ 1")!r}))
    return info
"""


#: Init returns; play counts and writes the count.
COUNT = "60 ee1010 ad1010 8d00d4 60 00 00 00 00 00 00"


def psid(code, play=0x1001):
    """A PSID of `code` at $1000, init there."""
    return write_psid(
        load=0x1000, init=0x1000, play=play, image=bytes.fromhex(code), flags=0x14
    )


#: Init points the KERNAL's IRQ vector at a handler and returns; the handler acknowledges the
#: CIA (or the byte's place, a raster line) and leaves through the KERNAL's own exit.
HANDLER = "a90b 8d1403 a910 8d1503 60 ad{} 8d00d4 4c31ea"


@pytest.mark.parametrize(
    "code, play, found, aside",
    [
        (COUNT, 0x1001, [], False),
        ("60 ad12d0 8d00d4 60", 0x1001, ["$D012"], True),
        ("60 ad0ddc 8d00d4 60", 0x1001, ["$DC0D"], True),
        (HANDLER.format("0ddc"), 0, ["$DC0D"], False),
        (HANDLER.format("12d0"), 0, ["$D012"], True),
    ],
)
def test_loads(tmp_path, real, *, code, play, found, aside):
    """A device register loaded by the tune sets it aside, a latch its handler reads and what
    the KERNAL loads (the keyboard, by the exit taken) do not."""
    assert real
    (tmp_path / "t.sid").write_bytes(psid(code, play))
    got = stage.loads({"root": tmp_path, "row": {"path": "t.sid"}, "seconds": 0.5})
    assert got["aside"] == aside
    assert [a for song in got["songs"].values() for a in song] == found


LIFTED = {"outcome": "lifted", "seconds": 2.0, "bytes": 10}


@pytest.mark.parametrize(
    "lift, replay, want",
    [
        (LIFTED, {"outcome": "ok"}, "exact"),
        (LIFTED, {"outcome": "writes differ"}, "wrong writes"),
        (LIFTED, {"outcome": "run: error: _"}, "wrong writes"),
        (LIFTED, {"outcome": "trap deopt"}, "trap"),
        (LIFTED, {"outcome": "cycles"}, "trap"),
        (LIFTED, {"outcome": "link: _"}, "no build"),
        (LIFTED, {"outcome": "replay timeout"}, "replay timeout"),
        (LIFTED, {"outcome": "error"}, "replay error"),
        ({"outcome": "lift timeout"}, None, "lift timeout"),
        ({"outcome": "error", "type": "KeyError", "detail": "x"}, None, "lift error"),
        ({"outcome": "refused", "detail": "no"}, None, "refused"),
        (
            {"outcome": "refused", "detail": "$01F0, on the stack page, as an earlier"},
            None,
            "refused: stack page",
        ),
    ],
)
def test_outcome(lift, replay, want):
    """Each end of a tune has its class, one the rank or the limits know."""
    assert pair.outcome(lift, replay)[0] == want
    assert want in pair.RANK + pair.LIMITS


def test_outcome_names_the_first_difference():
    """The detail is the first failing song's call and writes."""
    songs = [
        {"song": 0, "outcome": "ok", "calls": 9},
        {"song": 1, "outcome": "writes differ", "call": 4, "want": [0, 1], "got": None},
    ]
    row = {"outcome": "writes differ", "songs": songs}
    assert (
        pair.outcome(LIFTED, row)[1]
        == "writes differ song 1 call 4 want [0, 1] got None"
    )


def test_report():
    """A pair is worse by rank alone; limits, stack-page refusals and other reasons apart."""
    a = {
        "same": ("exact", "", 10, 1.0),
        "wrong": ("exact", "", 10, 1.0),
        "fixed": ("wrong writes", "", 10, 1.0),
        "late": ("exact", "", 10, 1.0),
        "both": ("lift timeout", "", None, 10),
        "stack": ("exact", "", 10, 1.0),
        "why": ("trap", "call 3", 10, 1.0),
    }
    b = {
        "same": ("exact", "", 8, 2.0),
        "wrong": ("wrong writes", "", 8, 2.0),
        "fixed": ("exact", "", 8, 2.0),
        "late": ("lift timeout", "", None, 10),
        "both": ("lift timeout", "", None, 10),
        "stack": ("refused: stack page", "", None, 1.0),
        "why": ("trap", "call 2", 8, 2.0),
    }
    tunes = {k: {"path": k, "family": "f"} for k in [*a, "unrun"]}
    got = pair.report(tunes, a, b)
    groups = {"worse": "wrong", "better": "fixed", "limited": "late"}
    groups |= {"stack page": "stack", "changed": "why"}
    assert {k: [r["tune"] for r in got[k]] for k in groups} == {
        k: [v] for k, v in groups.items()
    }
    assert got["tunes"] == 7 and sum(n for *_, n in got["table"]) == 7
    lifted = got["lifted"]
    assert lifted["tunes"] == 4 and lifted["bytes"] == [40, 32]
    assert lifted["seconds"] == [4.0, 8.0] and lifted["median ratio"] == 2


class Timed:  # pylint: disable=too-few-public-methods
    """A stack whose lifts of `slow` need the longer limit, those of `never` more than any."""

    def __init__(self, name, slow, never=()):
        self.name = self.key = name
        self.needs = {t: 20 for t in slow} | {t: 1e9 for t in never}
        self.asked = []

    def bounded(self, name, item, limit):
        """The stage's outcome by the need of its tune."""
        self.asked.append((name, item["row"]["path"], limit))
        if name == "replay":
            return {"outcome": "ok"}
        late = self.needs.get(item["row"]["path"], 1) > limit
        return {"outcome": "lift timeout", "seconds": limit} if late else LIFTED


def test_alone(tmp_path):
    """The tunes one stack alone timed out are lifted again by that stack with the longer
    limit, once, and a named one wherever it timed out. Those rows are judged, their seconds
    not the loaded machine's."""
    args = SimpleNamespace(
        root="r", out=tmp_path, seconds=1, calls=2, timeout=10, rerun=60, rerun_jobs=1
    )
    args.replay_timeout, args.keep = 5, ()
    a, b = Timed("A", ["y"]), Timed("B", ["x", "y"], ["z"])
    tunes = {f"{i:08x}": {"path": p, "family": "f"} for i, p in enumerate("wxyz")}
    results = pair.Results(tmp_path / "r.sqlite")
    for entry in tunes.items():
        results.put(pair.pair(args, (a, b), entry))
    named = [t for t, row in tunes.items() if row["path"] == "y"]
    for given, asked in (((), ["x", "z"]), ((), []), (named, ["y"])):
        a.asked.clear()
        b.asked.clear()
        pair.alone(args, (a, b), results, tunes, given)
        assert bool(a.asked) == bool(given)
        lifts = [x for x in b.asked if x[0] == "lift"]
        assert lifts == [("lift", p, 60) for p in asked]
    judged = {tunes[t]["path"]: v for t, v in pair.judged(results, "B", tunes).items()}
    assert [judged[p][3] for p in "wxyz"] == [2.0, None, None, None]
    got = {path: v[0] for path, v in judged.items()}
    assert got == {
        "w": "exact",
        "x": "exact",
        "y": "exact",
        "z": "lift timeout",
    }


@pytest.fixture(name="hvsc")
def fixture_hvsc(tmp_path):
    """A tree of two tunes that lift and one that loads the raster line, and its catalog."""
    codes = [COUNT, COUNT.replace("8d00d4", "8d01d4"), "60 ad12d0 8d00d4 60"]
    names = ["a.sid", "b.sid", "raster.sid"]
    for name, code in zip(names, codes):
        (tmp_path / name).write_bytes(psid(code))
    files = survey.catalog(tmp_path, [(tmp_path / n, [n]) for n in names], True)
    path = tmp_path / "all.json"
    path.write_text(json.dumps(files), encoding="utf-8")
    return tmp_path, path, files["files"]


def test_stages(hvsc):
    """In one process: the order, a lift and its replay, a refusal, and the stack's identity."""
    root, catalog, files = hvsc
    ask = {"catalog": catalog, "seed": 1, "start": 1, "stop": 9}
    assert [k for k, _ in stage.order(ask)] == list(survey.sample(files, 1))[1:]
    tune = next(k for k, row in files.items() if row["path"] == "a.sid")
    item = {"root": root, "row": files[tune], "limit": 0.1, "calls": 3}
    item["dest"] = root / "lift" / tune
    item["lift"] = stage.warm(item)
    assert item["lift"]["outcome"] == "lifted" and item["lift"]["bytes"]
    assert stage.replay(item)["outcome"] == "ok"
    bad = stage.lift({**item, "dest": root / "lift" / "other"})
    assert (bad["outcome"], bad["type"]) == ("error", "ValueError")
    assert bad["at"].endswith(" write") and bad["at"].startswith("hvsc_discovery.py:")
    assert stage.replay({**item, "dest": root / "none"})["outcome"]
    assert stage.identity(None) == stage.identity(None)


def test_sweep(hvsc, tmp_path, capsys):
    """A stack against itself shows no difference and one that stores another value is worse
    in every tune; the tune that loads a device is set aside, and a second run lifts nothing.
    """
    root, catalog, _ = hvsc
    wrong = tmp_path / "wrong"
    (wrong / "sidlifter").mkdir(parents=True)
    (wrong / "sidlifter" / "hvsc_discovery.py").write_text(WRONG, encoding="utf-8")
    args = [str(root), "--catalog", str(catalog), "--tunes", "2", "--seconds", "0.1"]
    args += ["--timeout", "100", "--jobs", "2", "--keep", "B", "--stack", "A="]
    out = tmp_path / "same"
    assert pair.main([*args, "--out", str(out), "--stack", "B="]) == 0
    got = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert got["table"] == [["exact", "exact", 2]] and not got["changed"]
    assert [r["path"] for r in got["aside"].values()] == ["raster.sid"]
    kept = [p for p in (out / "lifts").rglob("*") if p.is_file()]
    assert sorted(p.name for p in kept) == ["lift.c"] * 2 + ["lift.h"] * 2
    assert all(p.parts[-3].startswith("B-") for p in kept)
    out, more = tmp_path / "wrong-out", [
        "--stack",
        f"B={wrong}",
        "--also",
        "raster.sid",
    ]
    assert pair.main([*args, "--out", str(out), *more]) == 1
    got = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert {r["path"] for r in got["worse"]} >= {"a.sid", "b.sid"}
    assert "exact -> wrong writes" in capsys.readouterr().out
    stamps = [p.stat().st_mtime_ns for p in sorted(out.glob("lifts/*/*/lift.c"))]
    assert pair.main([*args, "--out", str(out), *more]) == 1
    assert stamps == [
        p.stat().st_mtime_ns for p in sorted(out.glob("lifts/*/*/lift.c"))
    ]
    with pytest.raises(SystemExit, match="another sample or limits"):
        pair.main([*args, "--out", str(out), "--seed", "2", *more])
    with pytest.raises(SystemExit):
        pair.main([*args, "--out", str(out), "--also", "none.sid", *more[:2]])
    with pytest.raises(SystemExit):
        pair.main([*args, "--out", str(out), *more[:2], "--stack", "C="])


def test_release_ahead(hvsc, tmp_path):
    """The release alone leaves rows and no report; the pair run after it keeps them, those of
    its lifts included, and lifts the candidate's alone."""
    root, catalog, _ = hvsc
    args = [str(root), "--catalog", str(catalog), "--tunes", "2", "--seconds", "0.1"]
    args += ["--timeout", "100", "--jobs", "2", "--out", str(tmp_path / "o")]
    args += ["--stack", "A="]
    assert pair.main(args) == 0
    assert not (tmp_path / "o" / "report.json").exists()

    def rows():
        with sqlite3.connect(tmp_path / "o" / "results.sqlite") as db:
            return set(db.execute("select * from rows"))

    ahead = rows()
    assert {(s[0], stage) for s, stage, *_ in ahead} == {
        ("A", "loads"),
        ("A", "lift"),
        ("A", "replay"),
    }
    assert pair.main([*args, "--stack", "B="]) == 0
    added = rows() - ahead
    assert ahead <= rows() and {s[0] for s, *_ in added} == {"B"}
    got = json.loads((tmp_path / "o" / "report.json").read_text(encoding="utf-8"))
    assert got["table"] == [["exact", "exact", 2]]
