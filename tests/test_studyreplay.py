"""Compare real archived lifts, including a planted trap and a wrong SID write."""

import pytest

from sidlifter import (
    residue,
    stages,
    studyreplay,
)


def test_replay(tmp_path):
    """The host identifies a reached trap separately from a divergent stream."""
    path = tmp_path / "snapshot"
    sid = tmp_path / "test.sid"
    sid.write_bytes(residue.fuzz_psid("fuzz-loop-0"))
    stages.snapshot(sid.read_bytes(), path)
    assert studyreplay.replay(path, sid, 2)["status"] == "ok"
    assert studyreplay.check(path, sid, 2)["status"] == "ok"
    source = path / stages.C
    c = source.read_text(encoding="utf-8")
    token = "void tune_play(void) {"
    source.write_text(c.replace(token, token + " trap(42);"), encoding="utf-8")
    result = studyreplay.check(path, sid, 2)
    assert result["status"] == "trap" and result["trap"] == 42 and result["frame"] == 1
    source.write_text(
        c.replace(token, token + " io_write(0xD400, 0);"), encoding="utf-8"
    )
    assert studyreplay.check(path, sid, 2)["status"] == "mismatch"
    with pytest.raises(ValueError, match="positive"):
        studyreplay.check(path, sid, 0)
    sid.write_bytes(b"changed")
    assert studyreplay.replay(path, sid, 2)["status"] == "error"
    with pytest.raises(ValueError, match="identity"):
        studyreplay.check(path, sid, 2)
