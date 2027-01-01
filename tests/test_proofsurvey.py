"""Tests for sidlifter/proofsurvey.py on hand-assembled PSIDs, one per outcome: init does not
return, play address zero, play does not return, a play that loads hardware, one whose state
does not repeat, one refused for a call not returning, certified; the facts of a count of
calls; contained runs and resuming."""

import json
import os
import sys
from unittest.mock import patch

import pytest
from jennings.acme import assemble

from sidlifter import (
    fuzzplayer,
    ledger,
    proofsummary,
    proofsurvey as S,
)

PLAYERS = {
    "loop_init": "init:\n-   jmp -\nplay:\n    rts\n",
    "loop_play": "init:\n    rts\nplay:\n-   jmp -\n",
    "voice3": "init:\n    rts\nplay:\n    lda $d41b\n    sta $d400\n    rts\n",
    "raster": (
        "init:\n    rts\nplay:\n    lda $d012\n    bmi +\n    inc c\n"
        "+   lda c\n    sta $d400\n    rts\nc !byte 0\n"
    ),
    "counter": (
        "init:\n    rts\nplay:\n    inc c\n    bne +\n    inc c+1\n    bne +\n"
        "    inc c+2\n+   lda c+2\n    beq +\n    inc d\n+   rts\nc !byte 0, 0, 0\nd !byte 0\n"
    ),
    "late_loop": (
        "init:\n    rts\nplay:\n    inc c\n    bne +\n    inc c+1\n+   lda c+1\n"
        "    cmp #8\n    bne +\n-   jmp -\n+   rts\nc !byte 0, 0\n"
    ),
    "ok": (
        "init:\n    lda #0\n    sta pos\n    rts\nplay:\n    ldx pos\n    lda song,x\n"
        "    bpl +\n    inc extra\n+   sta $d400\n    inx\n    txa\n    and #3\n"
        "    sta pos\n    rts\nsong !byte 1, 2, 3, 4\npos !byte 0\nextra !byte 0\n"
    ),
}
#: An init installing its own interrupt handler, in a PSID whose play address is zero.
IRQ = (
    "init:\n    lda #<irq\n    sta $0314\n    lda #>irq\n    sta $0315\n    rts\n"
    "irq:\n    inc $d020\n    jmp $ea31\nplay:\n"
)


def psid(name):
    """The PSID of player `name` of :data:`PLAYERS`, or :data:`IRQ` with play zero."""
    if name == "irq":
        return assemble(
            fuzzplayer.HEADER.replace("!be16 play", "!be16 0") + IRQ + "}\n"
        )[0]
    return assemble(fuzzplayer.HEADER + PLAYERS[name] + "\n}\n")[0]


@pytest.fixture(scope="module", name="ok")
def fixture_ok():
    """The record of the certified player."""
    return S.survey(psid("ok"))


@pytest.mark.parametrize(
    "name,outcome,reached",
    [
        ("loop_init", "init does not return", []),
        ("irq", "play address zero", ["init"]),
        ("loop_play", "play does not return", ["init", "model"]),
        ("late_loop", "refused: a call does not return", ["init", "model", "play"]),
    ],
)
def test_outcomes(name, outcome, reached):
    """Each player stops at its outcome, with the milestones before it."""
    rec = S.survey(psid(name), {"play": 16})
    assert rec["outcome"] == outcome and rec["reached"] == reached
    assert "stage" not in rec and "error" not in rec


def test_irq_vector():
    """A play-zero tune's init names the vector it set to its handler."""
    rec = S.survey(psid("irq"))
    assert rec["stages"]["init"]["vectors"] == {"0314": 0x100B}
    assert rec["stages"]["init"]["returns"][0]["returns"]


def test_voice3_load_is_certified():
    """A play that loads voice 3's oscillator is certified for its every answer, the register
    recorded."""
    rec = S.survey(psid("voice3"), {"play": 4})
    assert rec["io"] == [0xD41B] and rec["outcome"] == "certified"


def test_hardware_load_is_refused():
    """A play that loads another hardware register is refused, the register recorded."""
    rec = S.survey(psid("raster"), {"play": 4})
    assert rec["io"] == [0xD012] and rec["outcome"].startswith("refused: ")
    assert rec["reached"] == ["init", "model", "play"]
    assert rec["stages"]["certificate"]["certify"] == []
    assert rec["detail"].startswith("entry $1001 ") and "ledger" not in rec["stages"]


def test_open_state_is_refused_forever():
    """A counter whose state does not repeat within the calls certified has no facts of
    every call."""
    rec = S.survey(psid("counter"), {"play": 4, "scope": {"mode": "forever"}})
    assert rec["outcome"].startswith("refused: ") and "$" not in rec["outcome"]
    stage = rec["stages"]["certificate"]
    assert stage["certify"] == [] and stage["scope"]["mode"] == "forever"


@pytest.mark.parametrize("name", ["counter", "late_loop"])
def test_calls_given_are_played(name):
    """The facts of a count of calls hold for a player with none of every call, and say
    so: the form, the calls and the scope."""
    opts = {"play": 4, "ledger": False, "scope": {"calls": 300}}
    rec = S.survey(psid(name), opts)
    stage = rec["stages"]["certificate"]
    assert rec["outcome"] == "certified" and stage["scope"]["mode"] == "calls"
    (cert,) = stage["certify"]
    assert (cert["form"], cert["calls"], cert["scope"]) == (
        "played",
        300,
        {"calls": 300},
    )
    assert cert["exact"]["by"] == "play" and cert["closed"] is False


def test_certified(ok):
    """The certified player has a certificate, and the ledger holds each byte of its image:
    the side no song takes is synth's, its instruction synthetic where synth closes the side
    and unrun code where it does not."""
    assert ok["outcome"] == "certified"
    assert ok["reached"] == ["init", "model", "play", "certified", "ledger"]
    stage = ok["stages"]["certificate"]
    assert stage["certify"][0]["calls"] == 5 and stage["certify"][0]["seconds"] >= 0
    assert stage["scope"] == {"mode": "forever", "calls": None, "why": "default"}
    led = ok["stages"]["ledger"]
    assert sum(led["union"].values()) == led["image"]
    assert led["union"]["song"] == 4 and sum(led["sides"].values()) == 1
    assert led["candidates"] + led["union"]["synthetic"] == 3
    assert ok["io"] == [] and ok["multispeed"] is False


def test_all_songs():
    """Every song is surveyed with the start song first."""
    data = bytearray(psid("ok"))
    data[0x0E:0x12] = bytes([0, 3, 0, 2])
    rec = S.survey(bytes(data), {"songs": "all", "ledger": False})
    assert len(rec["stages"]["init"]["returns"]) == 3
    assert rec["outcome"] == "certified"


def test_basic_rsid():
    """An RSID with the C64 BASIC flag is out of the model."""
    data = bytearray(psid("ok"))
    data[0:4], data[0x77] = b"RSID", data[0x77] | 2
    assert S.survey(bytes(data))["outcome"] == "init: C64 BASIC"


def test_tool_error(monkeypatch):
    """An exception in a stage is a tool error naming it; past certification the outcome
    stands."""
    monkeypatch.setattr(
        ledger, "Runs", lambda *a, **k: (_ for _ in ()).throw(KeyError(7))
    )
    rec = S.survey(psid("ok"))
    assert rec["outcome"] == "certified"
    assert rec["error"] == {"stage": "ledger", "type": "KeyError", "message": "7"}
    rec = S.survey(b"PSID")
    assert rec["outcome"] == "tool error" and rec["error"]["stage"] == "init"


def test_memory(monkeypatch):
    """Running out of memory is an outcome naming the stage."""

    def boom(*_a, **_k):
        raise MemoryError

    monkeypatch.setattr(S.C, "Calls", boom)
    rec = S.survey(psid("ok"))
    assert rec["outcome"] == "memory" and rec["detail"] == "play"


def test_refused_reasons():
    """A refusal's reason is shared across tunes: no entry, no address, no count."""
    assert S.refused("entry $1001 loads a volatile address at $1003") == (
        "loads a volatile address at $1003"
    )
    late = "entry $1001 is not certified: a call after 0 ended at 'cycles', not its RTS"
    assert S.refused(late) == "a call does not return"
    assert S.refused("entry $1001: call 2047 ends Jam") == "a call does not return"
    assert S.refused("entry $1001: control: how") == "control"
    assert S.generic("at $1F00 after 12 calls") == "at # after # calls"


def test_helpers():
    """Buckets, CIA timer, allocation and CPU slots."""
    assert S.bucket(4096, S.SIZES, S.SIZE_LABELS) == "4-8K"
    assert S.bucket(100, S.SIZES, S.SIZE_LABELS) == "<2K"
    assert S.cia_timer([(0xDC04, 0x25), (0xDC05, 0x40), (0xDC04, 0x26)]) == 0x4026
    assert S.cia_timer([(0xD400, 1)]) is None
    assert S.allocate([10, 30, 60], 10).tolist() == [1, 3, 6]
    assert S.allocate([1, 1, 98], 3).tolist() == [0, 0, 3]
    assert S.allocate([2, 3], 10).tolist() == [2, 3]
    assert S.slots(range(8), 3) == [[0, 1], [2, 3], [4, 5]]
    assert S.slots(range(2), 4) == [[0], [1], [0], [1]]


def _tree(root):
    """An HVSC-like tree at `root` of three tunes and their Songlengths.md5."""
    names = {"A/ok.sid": "ok", "A/raster.sid": "raster", "B/loop_play.sid": "loop_play"}
    lines = ["[Database]"]
    for path, name in names.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(psid(name))
        lines += [f"; /{path}", "0" * 32 + "=0:01 1:02.5"]
    (root / "C").mkdir()
    (root / "C" / "bad.sid").write_bytes(b"XX")
    lines += ["; /C/bad.sid", "0" * 32 + "=0:01", "; /C/gone.sid", "0" * 32 + "=0:01"]
    (root / "DOCUMENTS").mkdir()
    (root / "DOCUMENTS" / "Songlengths.md5").write_text("\n".join(lines) + "\n")
    return names


def test_index_and_sample(tmp_path):
    """The index has each listed tune's facts or why not; the sample is seeded and
    stratified."""
    _tree(tmp_path)
    rows = S.index(tmp_path, tmp_path / "out", jobs=2)
    assert [r["path"] for r in rows][:3] == [
        "A/ok.sid",
        "A/raster.sid",
        "B/loop_play.sid",
    ]
    assert rows[0]["lengths"] == [1, 62.5] and rows[0]["strata"]["size"] == "<2K"
    assert "error" in rows[3] and "error" in rows[4]
    assert S.index(tmp_path, tmp_path / "out") == rows
    assert len(S.sample(rows, 0, 1)) == 3
    two = S.sample(rows, 2, 1)
    assert len(two) == 2 and two == S.sample(rows, 2, 1)


def test_run_resume_summary(tmp_path, capsys):
    """A run surveys each tune contained, a rerun none again, and the summary counts them."""
    _tree(tmp_path)
    out = tmp_path / "out"
    args = ["run", str(out), "--hvsc", str(tmp_path), "--all", "--jobs", "2"]
    args += ["--play", "16", "--cpu", "60", "--cpu-after", "60"]
    assert S.main(args) == 0
    lines = (out / "tunes.jsonl").read_text().splitlines()
    recs = {json.loads(x)["path"]: json.loads(x) for x in lines}
    assert recs["A/ok.sid"]["outcome"] == "certified"
    assert recs["B/loop_play.sid"]["outcome"] == "play does not return"
    assert recs["A/ok.sid"]["strata"]["format"] == "PSID"
    assert S.main(args) == 0
    assert (out / "tunes.jsonl").read_text().splitlines() == lines
    (tmp_path / "only").write_text("A/raster.sid\n")
    again = tmp_path / "again"
    assert (
        S.main([*args[:1], str(again), *args[2:], "--only", str(tmp_path / "only")])
        == 0
    )
    assert [json.loads(x)["path"] for x in (again / "tunes.jsonl").open()] == [
        "A/raster.sid"
    ]
    assert proofsummary.main([str(out)]) == 0
    text = capsys.readouterr().out
    assert "certified  1      33.3" in text and "$D012" in text
    assert "scopes: forever 1" in text


def child(conn, path, opts, limits):
    """Apply the test CPU budget at certification, leaving setup bounded by the wall timer."""

    def workload(*_args):
        S._limit(limits["cpu"])  # pylint: disable=protected-access
        return sum(range(sys.maxsize))

    with patch.object(S.runscope, "certify", workload):
        S.child(conn, path, opts, {**limits, "cpu": limits["wall"]})


def test_contained_limits(tmp_path):
    """A tune past its CPU limit or the wall clock is a timeout in the stage it was in."""
    path = tmp_path / "ok.sid"
    path.write_bytes(psid("ok"))
    ctx = S.context()
    lim = {"cpu": 1, "after": 1, "memory": 8, "wall": 120}
    rec = S.contained(str(path), {"play": 4}, lim, ctx, module="test_proofsurvey")
    assert rec["outcome"] == "timeout" and rec["killed"] == {
        "stage": "certificate",
        "why": "cpu",
    }
    rec = S.contained(str(path), {}, {**lim, "wall": 0}, ctx)
    assert rec["outcome"] == "timeout" and rec["killed"]["why"] == "wall"


def test_contained_closes(tmp_path):
    """Contained runs leave no file descriptors open behind them."""
    path = tmp_path / "ok.sid"
    path.write_bytes(psid("ok"))
    ctx, lim = S.context(), {"cpu": 30, "after": 30, "memory": 8, "wall": 120}
    S.contained(str(path), {"ledger": False}, lim, ctx)
    fds = len(os.listdir("/proc/self/fd"))
    for _ in range(4):
        rec = S.contained(str(path), {"ledger": False}, lim, ctx)
        assert rec["outcome"] == "certified" and "killed" not in rec
    assert len(os.listdir("/proc/self/fd")) == fds


def test_report(tmp_path):
    """The records sent: one per stage, each stage past certification granted its CPU,
    the last marked done."""
    sent, granted = [], []

    class Conn:  # pylint: disable=too-few-public-methods
        """A connection keeping what is sent."""

        def send(self, rec):
            """Keep the stage of `rec`, or that it is done."""
            sent.append("done" if rec.get("done") else rec["stage"])

    path = tmp_path / "ok.sid"
    path.write_bytes(psid("ok"))
    S.report(Conn(), path, {}, {"after": 3}, granted.append)
    assert sent == ["init", "play", "certificate", "ledger", "done"]
    assert granted == [3]


def test_ended():
    """A record of a process that ended without finishing names how."""
    rec = S.ended({"stage": "play", "stages": {}, "reached": []}, None, -11, 1.0)
    assert rec["outcome"] == "crash" and rec["killed"]["why"] == "signal 11"
    rec = S.ended({"stage": "ledger", "outcome": "certified"}, None, -24, 1.0)
    assert rec["outcome"] == "certified" and rec["killed"]["why"] == "cpu"
    rec = S.ended({"outcome": "certified", "done": True}, None, 255, 1.0)
    assert "killed" not in rec
    assert S.ended({"outcome": "certified", "done": True}, None, 0, 2.0) == {
        "outcome": "certified",
        "seconds": 2.0,
    }
