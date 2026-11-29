"""Tests for tools/orbitflow.py's shapes and tracker roles: trajectory facts of synthetic
columns, and a synthetic PSID whose play has a clock, a swung tick, an order position
advanced a row after its pattern ends, a vibrato behind a delay, a pulse sweep and a constant.
"""

import numpy as np
import pytest
from jennings.acme import assemble

import fuzzplayer
import orbitflow

PLAYER = """
init:
    rts
play:
    inc clk
    lda clk
    and #1
    beq +
    lda #$41
    sta $d404
+   lda pw
    clc
    adc #16
    sta pw
    sta $d402
    lda keep
    ora #0
    sta keep
    sta $d418
    dec tick
    bpl fx
    lda tempo
    eor #7
    sta tempo
    sta tick
    lda #3
    sta vdel
    ldy row
    cpy #4
    bne +
    ldy #0
    sty row
    ldx ord
    inx
    cpx #3
    bne ++
    ldx #0
++  stx ord
    jmp fx
+   ldx ord
    tya
    clc
    adc order,x
    tax
    lda notes,x
    sta $d401
    iny
    sty row
fx:
    lda vdel
    beq wobble
    dec vdel
    rts
wobble:
    lda vib
    clc
    adc vdir
    sta vib
    sta $d400
    beq +
    cmp #8
    bne ++
+   lda vdir
    eor #$fc
    sta vdir
++  rts
clk !byte 0
pw !byte 0
keep !byte 7
tick !byte 0
tempo !byte 3
row !byte 0
ord !byte 2
vdel !byte 0
vib !byte 0
vdir !byte 2
order !byte 0, 4, 8
notes !byte $10, $12, $14, $16, $20, $22, $24, $26, $30, $32, $34, $36
"""


@pytest.fixture(scope="module", name="rep")
def fixture_rep():
    """The report of the synthetic player and its symbols."""
    psid, syms = assemble(fuzzplayer.HEADER + PLAYER + "\n}\n")
    orbit = orbitflow.observe(psid, limit=4096)
    return orbitflow.report(orbitflow.machine_graph(orbit), orbit), syms


def _named(rep, sym):
    machines, syms = rep
    name = f"${syms[sym]:04X}"
    return next(m for m in machines["machines"].values() if name in m["members"])


def test_motion_of_ramps_oscillators_and_latches():
    """Steps, their negations, reversals, runs and reset targets of a column."""
    ramp = np.array([3, 2, 1, 0, 3, 2, 1, 0, 3], np.uint8)
    m = orbitflow.motion(ramp)
    assert (m["distinct"], m["changes"], m["step"], m["steps"]) == (4, 8, -1, 6)
    assert (m["back"], m["resets"], m["targets"], m["run"]) == (0, 2, 1, 3)
    assert orbitflow.shape(m) == "ramp" and orbitflow.counter(m)
    tri = np.array([0, 2, 4, 2, 0, 2, 4, 2, 0], np.uint8)
    t = orbitflow.motion(tri)
    assert (t["step"] in (2, -2), t["back"], t["reversals"]) == (True, 4, 3)
    assert orbitflow.shape(t) == "oscillator"
    jumps = orbitflow.motion(np.array([1, 9, 9, 4, 30, 30, 30, 2], np.uint8))
    assert jumps["held"] == 2 and orbitflow.shape(jumps) == "latch"
    assert orbitflow.shape(orbitflow.motion(np.zeros(5, np.uint8))) == "constant"
    flip = orbitflow.motion(np.array([0, 5, 0, 5], np.uint8))
    assert orbitflow.shape(flip) == "toggle" and not orbitflow.counter(flip)
    wrap = orbitflow.motion(np.arange(300, dtype=np.int64).astype(np.uint8))
    assert (wrap["step"], wrap["steps"], wrap["reversals"]) == (1, 299, 0)


def test_effects_by_shape_group_and_run():
    """A ramp slides, an oscillator vibrates, a latch running one step sweeps."""
    ramp = orbitflow.motion(np.arange(0, 64, 4, dtype=np.uint8))
    assert orbitflow.effects(["freq", "pulse"], ramp, ramp["run"]) == {
        "slide",
        "pulse sweep",
    }
    tri = orbitflow.motion(np.array([0, 2, 4, 2, 0, 2, 4, 2, 0], np.uint8))
    assert orbitflow.effects(["freq"], tri, 1) == {"vibrato"}
    notes = orbitflow.motion(np.array([1, 9, 30, 4, 60, 61, 62, 63, 64, 2], np.uint8))
    assert orbitflow.shape(notes) == "latch"
    assert orbitflow.effects(["cutoff"], notes, notes["run"]) == {"filter sweep"}
    assert not orbitflow.effects(["cutoff"], notes, orbitflow.RUN - 1)
    assert not orbitflow.effects(["control"], ramp, ramp["run"])


def test_shapes_of_the_player(rep):
    """Each cell's shape from its trajectory."""
    want = {
        "clk": "ramp",
        "pw": "ramp",
        "keep": "constant",
        "tempo": "toggle",
        "vib": "oscillator",
        "vdel": "ramp",
    }
    assert {s: _named(rep, s)["shape"] for s in want} == want


def test_tracker_roles_of_the_player(rep):
    """Clock, tick and its swing, order position and pattern row, delay and effects."""
    want = {
        "clk": "clock",
        "tick": "tick",
        "tempo": "swing",
        "ord": "order position",
        "row": "pattern row",
        "vdel": "delay",
        "vib": "vibrato",
        "pw": "pulse sweep",
    }
    for sym, tag in want.items():
        assert tag in _named(rep, sym)["tracker"], sym
    assert not _named(rep, "keep")["tracker"]
    assert "order position" not in _named(rep, "row")["tracker"]


def test_steps_and_falls():
    """Transitions by one signed step, and those moving down."""
    assert orbitflow.falls(np.array([0, 1, 2, 0, 1, 255], np.uint8)) == 2
    assert orbitflow.stepped(np.array([4, 3, 1, 0], np.uint8), -1).tolist() == [
        True,
        False,
        True,
    ]
