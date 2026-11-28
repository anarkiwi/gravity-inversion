"""Tests for tools/proofsummary.py: the funnel, strata, distributions, reasons, I/O and
error tables of hand-made survey records."""

import json

import proofsummary as P


def rec(path, reached, outcome, **kw):
    """A survey record of tune `path` that reached milestones `reached`."""
    strata = {"format": "PSID", "play": "set", "songs": "1", "timing": "vbi"}
    strata |= {"size": kw.pop("size", "<2K")}
    return {
        "path": path,
        "reached": reached,
        "outcome": outcome,
        "strata": strata,
        "stages": kw.pop("stages", {}),
        **kw,
    }


CERT = ["init", "model", "play", "certified"]


def certified(path, calls, seconds, untouched, unexplained, **kw):
    """A certified, forced and ledgered record."""
    stages = {
        "certificate": {"certify": [{"calls": calls, "form": "Certificate"}]},
        "forcing": {"instructions": [10, 15], "one_way": [3, 1], "strays": 1},
        "ledger": {
            "union": {"untouched": untouched, "song": 100 - untouched},
            "image": 100,
            "unexplained": unexplained,
            "entries": ["code", "data"],
        },
    }
    stages["certificate"]["seconds"] = seconds
    return rec(path, [*CERT, "forced", "ledger"], "certified", stages=stages, **kw)


#: The dependent sites of a tune: a timer read steering a branch twice, a raster read a
#: table index.
SITES = [
    {"register": 0xDC04, "steers": "branch", "detail": "the read at $1000"},
    {"register": 0xDC04, "steers": "branch", "detail": "the read at $1008"},
    {"register": 0xD012, "steers": "access", "detail": "the read at $1010"},
]
RECORDS = [
    certified("a", 10, 1.0, 20, 10, io=[0xD020], size="4-8K", hardware="independent"),
    certified("b", 30, 3.0, 40, 30, io=[], hardware="none"),
    rec(
        "c",
        ["init", "model", "play"],
        "dependent on input",
        io=[0xD012, 0xD020],
        stages={"certificate": {"dependent": SITES}},
        hardware="dependent",
    ),
    rec("d", ["init"], "play address zero", multispeed=True),
    rec("e", [], "init does not return"),
    *(
        rec(f"z{k}", ["init", "model", "play"], "no cover point", io=[0xD012])
        for k in range(7)
    ),
]


def test_funnel():
    """Each milestone's count with its percent of the sample and of the step before."""
    got = P.funnel(RECORDS)
    assert got[0] == ("sampled", 12, 100.0, 100.0)
    assert got[1] == ("init", 11, 91.7, 91.7)
    assert got[2] == ("model", 10, 83.3, 90.9)
    assert got[3] == ("play", 10, 83.3, 100.0)
    assert got[4] == ("certified", 2, 16.7, 20.0)
    assert P.percent(1, 0) == 0.0


def test_breakdown():
    """Per stratum value its sample and each milestone; sizes in ascending order."""
    got = P.breakdown(RECORDS, "size")
    assert [v for v, _, _ in got] == ["<2K", "4-8K"]
    assert got[1] == ("4-8K", 1, [(1, 100.0)] * 4)
    assert got[0][1] == 11 and got[0][2][3] == (1, 9.1)
    ms = {v: n for v, n, _ in P.breakdown(RECORDS, "multispeed")}
    assert ms == {"unknown": 11, "yes": 1}
    assert P.value({"multispeed": False}, "multispeed") == "no"


def test_spread_and_certificates():
    """Percentiles and maximum, and per certified tune its calls and seconds."""
    assert P.spread([]) == (0, 0.0, 0.0, 0.0, 0.0)
    n, p50, p90, p99, top = P.spread(range(101))
    assert (n, p50, p90, p99, top) == (101, 50.0, 90.0, 99.0, 100.0)
    calls, seconds, forms = P.certificates(RECORDS)
    assert calls == [10, 30] and seconds == [1.0, 3.0] and forms == {"Certificate": 2}
    assert P.ledger_fractions(RECORDS) == ([0.2, 0.4], [0.1, 0.3])
    assert P.forcing(RECORDS) == ([5, 5], [1, 1], [1, 1])
    total, image, each, kinds = P.classes(RECORDS)
    assert total == {"untouched": 60, "song": 140} and image == 200
    assert each == [2, 2] and kinds == {"code": 2, "data": 2}


def test_reasons_and_io():
    """Reasons most common first with at most five examples; I/O by tunes reading it."""
    got = P.reasons(RECORDS)
    assert list(got) == [
        "no cover point",
        "dependent on input",
        "init does not return",
        "play address zero",
    ]
    assert got["no cover point"] == (7, [f"z{k}" for k in range(5)])
    killed = rec("k", ["init"], "timeout", killed={"stage": "play", "why": "cpu"})
    assert P.reason(killed) == "timeout: cpu in play"
    open_ = rec("o", CERT[:3], "no cover point", detail="replay: more than # runs")
    assert P.reason(open_) == "no cover point: replay"
    assert P.io_table(RECORDS, False) == [(0xD012, 8), (0xD020, 1)]
    assert P.io_table(RECORDS, True) == [(0xD020, 1)]
    assert P.hardware(RECORDS) == {"independent": 1, "none": 1}
    assert P.dependence([*RECORDS, rec("y", [], "x", stages={})]) == [
        ("$D012", "access", 1, 1, "c", "the read at $1010"),
        ("$DC04", "branch", 1, 2, "c", "the read at $1000"),
    ]


def test_errors_and_walks():
    """Tool errors grouped by stage, type and generic message; kills past certification;
    walk totals."""
    err = {"stage": "forcing", "type": "KeyError", "message": "at $1000"}
    recs = [
        rec("p", [], "tool error", error=err),
        rec("q", [], "tool error", error={**err, "message": "at $2000"}),
        rec("r", CERT, "certified", killed={"stage": "ledger", "why": "cpu"}),
        rec("s", [], "timeout", killed={"stage": "play", "why": "wall"}),
    ]
    got = P.errors(recs)
    assert got == {
        ("forcing", "KeyError", "at #"): (2, "p"),
        ("ledger", "killed", "cpu"): (1, "r"),
    }
    walk = {"instructions": {"forced": 10, "all": 14}, "patches": 2}
    w = [
        rec(
            "t", ["walked"], "certified", stages={"walk": {**walk, "reasons": {"x": 2}}}
        ),
        rec(
            "u", ["walked"], "certified", stages={"walk": {**walk, "reasons": {"x": 1}}}
        ),
    ]
    assert P.walks(w) == ([4, 4], [2, 2], {"x": 3})


def test_summary(tmp_path):
    """The printed summary of a run directory has each section."""
    lines = [json.dumps(r) for r in RECORDS]
    (tmp_path / "tunes.jsonl").write_text("\n".join(lines) + "\n")
    walked = rec("a", ["walked"], "certified")
    walked["stages"]["walk"] = {
        "instructions": {"forced": 1, "all": 2},
        "patches": 0,
        "reasons": {},
        "seconds": 2.5,
    }
    (tmp_path / "walk.jsonl").write_text(json.dumps(walked) + "\n")
    run = {"kind": "run start", "time": 0, "load": [1.0, 2.0, 3.0], "seed": 1}
    (tmp_path / "runs.jsonl").write_text(json.dumps(run) + "\n")
    text = "\n".join(P.summary(tmp_path))
    assert "run start 1970-01-01 00:00 UTC load 1.0 2.0 3.0" in text
    assert "certified  2      16.7       20.0" in text
    assert "$D012    8" in text and "Walkback subsample" in text
    assert "tunes 1, walked 1" in text
    assert any(x.split()[:3] == ["walk", "seconds", "1"] for x in text.splitlines())
    assert "untouched  60     30.0" in text and "entry kinds: code 2, data 2" in text
    assert "certified, input-independent: 1 (8.3% sampled)" in text
    assert "$DC04     branch  1      2      c        the read at $1000" in text
