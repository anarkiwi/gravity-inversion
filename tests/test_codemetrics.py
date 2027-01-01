"""Tests for sidlifter/codemetrics.py: information, redundancy and lift bytes per instruction."""

from argparse import Namespace
from functools import cache
import json
import os
import tomllib

import numpy as np
import pytest
from virtuous_cycles.adapters import get_adapter

from sidlifter import (
    codemetrics as cm,
    owners,
)
from sidlifter.constructs import ROOT

LDA_IMM, STA_ABS, RTS, INX = 0xA9, 0x8D, 0x60, 0xE8

HAND = """#include "driver.h"
static volatile uint8_t *const sid = (volatile uint8_t *)0xD400;
static uint8_t t;
void tune_init(uint8_t s) { t = s; sid[24] = 15; }
void tune_play(void) { sid[1] = t; t += 3; }
"""


def seq(*ops):
    """Bytes of `ops`, each opcode followed by zero operand bytes to its length."""
    out = []
    for op in ops:
        out += [op] + [0] * (int(cm.LEN[op]) - 1)
    return np.array(out, np.uint8)


def test_compressed_counts_information_not_length():
    """Repeated bytes compress below the same length of varied bytes; the size is fixed."""
    rng = np.random.default_rng(1)
    varied = rng.integers(0, 256, 2048, dtype=np.uint8)
    flat = np.tile(varied[:64], 32)
    assert cm.compressed(flat) < cm.compressed(varied) // 4
    assert cm.compressed(varied) == cm.compressed(varied.copy())


def test_opcodes_sweep_lengths():
    """A linear sweep steps by each opcode's length; a cut-short last instruction keeps its
    bytes."""
    ops, lens = cm.opcodes(np.array([LDA_IMM, 1, STA_ABS, 0, 0xD4, RTS, STA_ABS, 9]))
    assert ops.tolist() == [LDA_IMM, STA_ABS, RTS, STA_ABS]
    assert lens.tolist() == [2, 3, 1, 2]


def test_redundancy_masks_operands():
    """Two functions with the same opcodes under different operands are all redundant; a
    sequence occurring once is not."""
    a = np.array([LDA_IMM, 1, STA_ABS, 0x00, 0xD4] * 4, np.uint8)
    b = np.array([LDA_IMM, 7, STA_ABS, 0x18, 0xD4] * 4, np.uint8)
    assert cm.redundancy([a, b]) == 1.0
    c = seq(*(LDA_IMM, STA_ABS, INX, RTS, LDA_IMM, INX, INX, STA_ABS, RTS))
    assert cm.redundancy([c]) == 0.0


def test_redundancy_counts_covered_bytes():
    """Only the bytes of instructions inside a repeated window count, over all code."""
    rep = seq(LDA_IMM, STA_ABS, INX, LDA_IMM, STA_ABS, INX, RTS, RTS)
    one = np.concatenate([rep, seq(INX, INX, LDA_IMM)])
    two = np.concatenate([seq(STA_ABS), rep])
    total = len(one) + len(two)
    assert cm.redundancy([one, two]) == pytest.approx(2 * len(rep) / total)


def test_redundancy_never_crosses_functions():
    """A sequence split over two functions is no window; short code has none."""
    whole = seq(LDA_IMM, STA_ABS, INX, LDA_IMM, STA_ABS, INX, RTS, RTS)
    assert cm.redundancy([whole[:6], whole[6:], whole[:6], whole[6:]]) == 0.0
    assert cm.redundancy([]) == 0.0
    assert cm.redundancy([seq(RTS)], n=2) == 0.0


def test_inline_markers_dropped():
    """A marker printed inside a statement goes; one on its own line stays."""
    text = '#line 7 "6502"\n  __attribute__((fallthrough)) #line 7 "6502";\n'
    want = '#line 7 "6502"\n  __attribute__((fallthrough));\n'
    assert owners.INLINE_MARK.sub("", text) == want


def test_lift_per_class():
    """Artifact bytes by class per instruction; unnamed translation bytes are unmarked; the
    instructions' own bytes apart."""
    own = {("6502", 1): 30, ("frame", 2): 6, ("copy", 1): 4, ("gen_host.c", 3): 10}
    per, insn = cm.lift(own, 10)
    assert per["frame"] == 0.6 and per["copy"] == 0.4 and per["unmarked"] == 1.0
    assert per["total"] == 2.0 and per["check"] == 0 and insn == 3.0


def test_keys_and_spreads():
    """Ratchet keys per tune, information only with a hand rewrite; spreads relative to the
    least value."""
    found = {
        "compressed": 100,
        "redundancy": 0.123456,
        "insn": 9.5,
        "lift": {"total": 1.0, "frame": 0.5},
    }
    k = cm.keys("t", found)
    assert k == {
        "t:compressed": 100,
        "t:redundancy": 0.1235,
        "t:insn": 9.5,
        "t:lift": 1.0,
        "t:lift:frame": 0.5,
    }
    assert cm.keys("t", dict(found, information=1.23456))["t:information"] == 1.2346
    got = cm.spreads({"a": {"x": 100, "y": 0, "z": 0}, "b": {"x": 110, "y": 0, "z": 1}})
    assert got == {"x": pytest.approx(0.1), "y": 0.0, "z": float("inf")}


def test_tolerances():
    """A spread rounds up to the step, at least one step; a key valued 0 has none."""
    spread = {"a": 0.0123, "b": 0.0, "c": 0.0, "d": float("inf"), "e": 0.01}
    values = {"a": 5, "b": 2, "c": 0, "d": 1, "e": 3}
    assert cm.tolerances(spread, values) == {
        "a": 0.015,
        "b": 0.005,
        "d": float("inf"),
        "e": 0.01,
    }


def test_hand_dirs_and_compilers(tmp_path):
    """A tune with no hand directory has none; compilers are LABEL=CC."""
    (tmp_path / "t").mkdir()
    assert cm.hand_dir(tmp_path, "t") == tmp_path / "t"
    assert cm.hand_dir(tmp_path, "u") is None and cm.hand_dir(None, "t") is None
    assert cm.compilers(["a=cc1", "b=/x/cc"]) == {"a": "cc1", "b": "/x/cc"}
    with pytest.raises(ValueError):
        cm.compilers(["nolabel"])


@pytest.fixture(name="hand")
def fixture_hand(tmp_path):
    """A hand rewrite of commando: a tiny player, as DIR/commando/."""
    d = tmp_path / "hand" / "commando"
    d.mkdir(parents=True)
    (d / "play.c").write_text(HAND)
    return tmp_path / "hand"


@pytest.fixture(name="shared_lift")
def fixture_shared_lift(monkeypatch):
    """Reuse the original tune inputs while rebuilding each compiler and output mode."""
    monkeypatch.setattr(owners, "translation", cache(owners.translation))
    monkeypatch.setattr(cm, "executed", cache(cm.executed))


@pytest.mark.usefixtures("shared_lift")
@pytest.mark.local_library
def test_commando(tmp_path, hand, capsys):
    """Commando's code, built as the translation is, against a hand rewrite: the runtime is
    no code, every metric is measured, and the CLI prints the ratchet's keys and a table.
    """
    found = cm.measure("commando", tmp_path / "m", hand / "commando")
    assert 0 < found["hand"]["code"] < 200 < found["code"]
    assert found["information"] == found["compressed"] / found["hand"]["compressed"]
    assert found["redundancy"] == 0 and found["executed"] > 100
    assert found["insn"] > 1 and found["lift"]["total"] > 0
    rt = cm.runtime(tmp_path / "m" / "rt")
    assert "frame_wait" in rt and "main" not in rt
    assert cm.main(["commando", "--out", str(tmp_path / "c")]) == 0
    got = json.loads(capsys.readouterr().out)
    assert "commando:information" not in got and got["commando:lift"] > 0
    assert cm.main(["commando", "--out", str(tmp_path / "c"), "--table"]) == 0
    assert capsys.readouterr().out.splitlines()[2].startswith("| commando |")


@pytest.mark.usefixtures("shared_lift")
@pytest.mark.local_library
def test_noise_one_compiler_twice(tmp_path, hand, capsys):
    """The same compiler twice spreads nothing; $CC is restored."""
    cc = os.environ.get("CC", "mos-c64-clang")
    argv = ["commando", "--out", str(tmp_path), "--hand", str(hand)]
    assert cm.main([*argv, "--cc", f"a={cc}", "--cc", f"b={cc}"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got["metrics"]) == {"a", "b"}
    assert "commando:information" in got["spread"]
    assert all(v == 0 for v in got["spread"].values())
    assert os.environ.get("CC") == (cc if "CC" in os.environ else None)
    assert cm.main([*argv, "--cc", f"a={cc}", "--table"]) == 0
    assert "| commando |" in capsys.readouterr().out
    assert cm.main([*argv, "--cc", f"a={cc}", "--tolerance"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert '"commando:compressed" = 0.005' in lines


def _build_inputs(tune, out, hand, *, ns):
    """Record the inputs dispatched to each tune's isolated build directory."""
    out.mkdir()
    return tune, out, hand, ns


def test_parallel_builds(monkeypatch, tmp_path, hand):
    """The parallel pass retains input order, sweeps and each tune's own hand source."""
    monkeypatch.setattr(cm, "measure", _build_inputs)
    args = Namespace(out=tmp_path, hand=hand, jobs=2, sweep=[4, 8])
    tunes = ["incoherent", "commando", "incoherent"]
    got = cm.measure_all(tunes, args)
    assert list(got) == ["incoherent", "commando"]
    assert got["incoherent"] == ("incoherent", tmp_path / "incoherent", None, [4, 8])
    assert got["commando"] == (
        "commando",
        tmp_path / "commando",
        hand / "commando",
        [4, 8],
    )


def test_ratchet_config_runs_the_tool():
    """The `codemetrics` metric runs the tool, with per-key tolerances for its keys."""
    cfg = tomllib.loads((ROOT / "virtuous-cycles.toml").read_text(encoding="utf-8"))
    metric = next(m for m in cfg["metric"] if m["name"] == "codemetrics")
    assert metric["options"]["run"].startswith("python3 -m sidlifter.codemetrics")
    assert get_adapter(metric["adapter"]) is not None
    assert all(":" in k and v >= 0 for k, v in metric["tolerance"].items())
