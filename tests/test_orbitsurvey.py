"""Tests for tools/orbitsurvey.py: one tune's record per outcome on hand-assembled PSIDs, a
contained resumable run over a small HVSC tree, and the summary's distributions, per-voice
copies and ground truth agreement."""

import json

import pytest
from jennings.acme import assemble

import fuzzplayer
import orbitsurvey as O

PLAYERS = {
    "ok": (
        "init:\n    rts\nplay:\n    dec tick\n    bpl +\n    lda #2\n    sta tick\n"
        "    ldx pos\n    lda song,x\n    sta $d401\n    inx\n    txa\n    and #3\n"
        "    sta pos\n+   rts\ntick !byte 0\npos !byte 0\nsong !byte 1, 2, 3, 4\n"
    ),
    "loop_init": "init:\n-   jmp -\nplay:\n    rts\n",
    "loop_play": "init:\n    rts\nplay:\n-   jmp -\n",
}


def psid(name, play=True, magic="PSID", flags=0):
    """The PSID of player `name`, with play zero, another magic or header flags."""
    head = fuzzplayer.HEADER
    if not play:
        head = head.replace("!be16 play", "!be16 0")
    head = head.replace('!text "PSID"', f'!text "{magic}"')
    head = head.replace("!be16 0,0,0", f"!be16 {flags},0,0")
    return assemble(head + PLAYERS[name] + "\n}\n")[0]


def test_outcomes_of_one_tune():
    """A tune's record: its report and graph, or the outcome that stopped it."""
    rec = O.survey(psid("ok"))
    assert rec["outcome"] == "ok" and set(rec["stages"]) == {
        "init",
        "orbit",
        "machines",
        "report",
    }
    tags = {t for m in rec["report"]["machines"].values() for t in m["tracker"]}
    assert "tick" in tags and "program" in str(tags)
    kinds = {k for k, _ in rec["graph"]["nodes"].values()}
    assert kinds == {"cell", "song", "sid"} and rec["graph"]["edges"]
    assert O.survey(psid("ok", play=False))["outcome"] == "play address zero"
    assert O.survey(psid("loop_init"))["outcome"] == "init does not return"
    basic = O.survey(psid("ok", magic="RSID", flags=2))
    assert basic["outcome"] == "init: C64 BASIC" and not basic["stages"]
    sent = []
    O.survey(psid("ok"), emit=lambda r: sent.append(r["stage"]))
    assert sent == ["init", "orbit", "machines", "report"]


def test_errors_of_one_tune(monkeypatch):
    """A jennings refusal names its stage; any other exception is a tool error."""
    rec = O.survey(psid("loop_play"))
    assert rec["outcome"].startswith("orbit: ") and rec["detail"]

    def broken(_orbit):
        raise ValueError("no graph")

    monkeypatch.setattr(O.orbitflow, "machine_graph", broken)
    rec = O.survey(psid("ok"))
    assert rec["outcome"] == "tool error" and rec["error"] == {
        "stage": "machines",
        "type": "ValueError",
        "message": "no graph",
    }

    def full(_orbit):
        raise MemoryError

    monkeypatch.setattr(O.orbitflow, "machine_graph", full)
    assert O.survey(psid("ok"))["outcome"] == "memory"


def _tree(root):
    """A HVSC tree of two tunes listed in its Songlengths."""
    for name in ("ok", "loop_init"):
        (root / "A").mkdir(exist_ok=True)
        (root / "A" / f"{name}.sid").write_bytes(psid(name))
    docs = root / "DOCUMENTS"
    docs.mkdir()
    text = "".join(f"; /A/{n}.sid\nabc=0:10\n" for n in ("ok", "loop_init"))
    (docs / "Songlengths.md5").write_text("[Database]\n" + text, "latin-1")


def test_run_resume_and_summary(tmp_path, capsys):
    """A contained run records each tune once, a rerun none again, and the summary scores
    the ground truth."""
    _tree(tmp_path)
    out = tmp_path / "out"
    args = ["run", str(out), "--hvsc", str(tmp_path), "-n", "0", "--jobs", "2"]
    assert O.main(args + ["--cpu", "60", "--limit", "4096"]) == 0
    lines = (out / "tunes.jsonl").read_text().splitlines()
    recs = {json.loads(x)["path"]: json.loads(x) for x in lines}
    assert recs["A/ok.sid"]["outcome"] == "ok"
    assert recs["A/loop_init.sid"]["outcome"] == "init does not return"
    assert O.main(args) == 0
    assert (out / "tunes.jsonl").read_text().splitlines() == lines
    pos = next(
        n
        for n, m in recs["A/ok.sid"]["report"]["machines"].items()
        if m["role"] == "program"
    )
    truth = tmp_path / "truth.json"
    truth.write_text(json.dumps({"A/ok.sid": {pos: ["program"], "$FFFF": ["tick"]}}))
    assert O.main(["summary", str(out), "--truth", str(truth)]) == 0
    text = capsys.readouterr().out
    assert "  ok: 1" in text and "A/ok.sid: 1/1 (1)" in text
    assert (out / "summary.txt").read_text() == text
    (tmp_path / "only").write_text("A/ok.sid\n")
    again = tmp_path / "again"
    only = [
        "run",
        str(again),
        "--hvsc",
        str(tmp_path),
        "--only",
        str(tmp_path / "only"),
    ]
    assert O.main(only + ["--jobs", "1"]) == 0
    assert [json.loads(x)["path"] for x in (again / "tunes.jsonl").open()] == [
        "A/ok.sid"
    ]


def _machine(role, shape, tracker=(), *, voice=None, groups=(), members=("$1000",)):
    return {
        "role": role,
        "shape": shape,
        "tracker": list(tracker),
        "voice": voice,
        "groups": list(groups),
        "members": list(members),
    }


RECORDS = [
    {
        "path": "a",
        "outcome": "ok",
        "report": {
            "machines": {
                "x": _machine("flag", "ramp", ["tick"], members=["$1000"]),
                "y": _machine(
                    "modulator",
                    "ramp",
                    ["slide"],
                    voice=0,
                    groups=["freq"],
                    members=["$1001"],
                ),
                "z": _machine(
                    "modulator", "ramp", voice=1, groups=["freq"], members=["$1008"]
                ),
                "w": _machine("flag", "toggle", members=["$1002"]),
            }
        },
    },
    {
        "path": "b",
        "outcome": "ok",
        "report": {"machines": {"v": _machine("program", "ramp", ["program (freq)"])}},
    },
    {"path": "c", "outcome": "timeout"},
]


@pytest.mark.parametrize(
    "fn,want",
    [
        (
            O.distribution,
            {
                "flag": (2, 1),
                "modulator": (2, 1),
                "program": (1, 1),
                "total": (5, 2),
            },
        ),
        (O.tracker_roles, {"none": 2, "tick": 1, "slide": 1, "program": 1}),
        (O.copies, (2, 2)),
        (O.untagged, {"flag": (1, 2), "modulator": (1, 2), "program": (0, 1)}),
        (
            O.shapes,
            {
                ("modulator", "ramp"): 2,
                ("flag", "ramp"): 1,
                ("flag", "toggle"): 1,
                ("program", "ramp"): 1,
            },
        ),
    ],
)
def test_distributions(fn, want):
    """Each distribution over the surveyed machines."""
    assert fn(RECORDS) == want


def test_agreement_and_summary():
    """A labelled cell agrees where its machine carries a label it expects."""
    truth = {
        "a": {"$1000": ["tick"], "$1002": ["delay"], "$1001": ["vibrato", "slide"]},
        "c": {"$1000": ["tick"]},
    }
    got = O.agreement(RECORDS, truth)
    assert got["a"][:3] == (2, 3, 0) and got["c"][:3] == (0, 0, 1)
    assert ("$1002", ["delay"], ["flag", "toggle"]) in got["a"][3]
    text = "\n".join(O.summary(RECORDS, truth))
    assert "catch-all ('flag',): 40.0%" in text and "-- $1002" in text
    assert "per-voice copies left apart: 2 of 2" in text
    assert O.outcomes(RECORDS)[0] == ("ok", 2, ["a", "b"])
