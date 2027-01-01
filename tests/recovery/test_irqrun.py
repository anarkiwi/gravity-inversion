"""Tests for running interrupt-path translations on the timed machine."""

import json

import pytest

from sidlifter.recovery import benchmark, c64run, irqrun

STEP = """#include "lift.h"
uint32_t moses_step_v1(Registers *s, uint8_t opcode, void *ctx, Access bus) {
  uint32_t t0 = bus(ctx, FETCH, s->pc + 1, 0);
  s->a = (uint8_t)(t0 + opcode);
  s->pc += 2;
  return 2;
}
"""
ABI = """#pragma once
#include <stdint.h>
typedef struct { uint16_t pc; uint8_t a, x, y, sp, p; } Registers;
typedef uint8_t (*Access)(void *, uint8_t, uint16_t, uint8_t);
enum { FETCH, LOAD, STORE, PULL, PUSH, READ };
uint32_t moses_step_v1(Registers *, uint8_t, void *, Access);
"""


@pytest.fixture(name="lift")
def lift_fixture(tmp_path, monkeypatch):
    """A step function with its recorded scope, and a machine that counts songs."""
    path = tmp_path / "lift.c"
    path.write_text(STEP, encoding="utf8")
    path.with_suffix(".h").write_text(ABI, encoding="utf8")
    path.with_name("info.json").write_text(
        json.dumps({"cycles": {"1": 700, "2": 300}}), encoding="utf8"
    )
    (tmp_path / "tune.sid").write_bytes(b"image")
    monkeypatch.setattr(irqrun, "sid_image", bytes)
    return path


def test_scope_and_run(lift, tmp_path, monkeypatch):
    """Every song runs for its recorded cycles against the library built."""
    seen = []

    def verify(image, song, cycles, library):
        seen.append((image, song, cycles, library.name))
        return song * 10

    monkeypatch.setattr(irqrun.interrupt, "verify_translation", verify)
    assert irqrun.scope(lift) == {"1": 700, "2": 300}
    measured = benchmark.runner(lift, 5, tmp_path / "tune.sid")
    (tmp_path / "work").mkdir()
    arm = measured(lift, tmp_path / "work")
    assert seen == [(b"image", 1, 700, "lift.so"), (b"image", 2, 300, "lift.so")]
    assert arm["writes"] == [10, 20] and arm["cycles"] == 1000 and arm["peak"] == 700
    assert arm["bytes"] > 0 and not c64run.judge(arm, arm)
    assert c64run.judge(arm, {**arm, "writes": [10, 21]}) == ["writes differ at call 1"]


def test_failures_are_classified(lift, tmp_path, monkeypatch):
    """A divergence and a compiler rejection are failures of their stage."""

    def diverge(*_):
        raise ValueError("song 1 SID write 3: (1, 2) != (1, 3)")

    monkeypatch.setattr(irqrun.interrupt, "verify_translation", diverge)
    ran = irqrun.measure(lift, tmp_path, tmp_path / "tune.sid", {"1": 5})
    assert ran["stage"] == "run" and ran["cause"].startswith("run: song _ SID write")

    def untranslated(*_):
        raise RuntimeError("untranslated opcode $4C at $DC04")

    monkeypatch.setattr(irqrun.interrupt, "verify_translation", untranslated)
    ran = irqrun.measure(lift, tmp_path, tmp_path / "tune.sid", {"1": 5})
    assert ran["cause"] == "run: untranslated opcode $_ at $_"
    lift.write_text(STEP.replace("s->a", "s->missing"), encoding="utf8")
    assert irqrun.measure(lift, tmp_path, None, {})["stage"] == "compile"
