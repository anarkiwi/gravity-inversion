"""Fuzz the transliteration with synthetic players from sidlifter/fuzzplayer.py.

Each player dispatches one voice routine as a loop, by JSR, by fall-through, or as unrolled and
self-modifying copies. The generated C must match its SID writes exactly, and should recover the
routine, need no more than three functions, and no gotos or flags (every body is structured).
"""

import subprocess

import pytest
from jennings.acme import assemble

from _lifts import FUZZ

from sidlifter import (
    cflow,
    costs,
    fuzzplayer,
    emitmetrics,
    mos,
    sidtrace,
)
from sidlifter.transliterate import code, trap_source, transliterate

DRIVER = mos.C64
FRAMES = 200
IDEAL_FUNCTIONS = 3
EXTRA_FUNCTIONS = {"brk": 1, "inlineargs": 1}
VOICE_REGS = range(0xD407, 0xD415)
RELOC = 0x2000


@pytest.fixture(name="player")
def fixture_player(translation):
    """Style, seed and generated code of one synthetic player."""
    name, unit = translation
    _, style, seed = name.split("-")
    return style, int(seed), unit


@pytest.mark.slow
@pytest.mark.parametrize("translation", FUZZ, indirect=True)
def test_exact(player, tmp_path):
    """The generated C, built for the C64, writes the SID as the original does."""
    _, _, unit = player
    (tmp_path / "fuzz.c").write_text(unit.text, encoding="utf-8")
    (tmp_path / "gen.h").write_text(unit.header, encoding="utf-8")
    prg = tmp_path / "fuzz.prg"
    subprocess.run(
        mos.command(f"-I{tmp_path}", f"-I{DRIVER}")
        + ["-o", prg, tmp_path / "fuzz.c", trap_source(tmp_path), DRIVER / "driver.c"],
        check=True,
    )
    _, writes, bad = sidtrace.compare(unit.psid, str(prg), FRAMES, 0)
    assert bad is None and writes


@pytest.mark.parametrize("translation", FUZZ, indirect=True)
def test_voice_routine(player):
    """Voice 2 and 3 registers are written through the voice index, never as constants."""
    _, _, unit = player
    functions = unit.info["provenance"]["functions"]
    bodies = set(functions).union(*(f.get("pieces", ()) for f in functions.values()))
    found = {
        cflow.constant(node["inner"][1])
        for name, definition in costs.functions(unit.tree)
        if name in bodies
        for node, _ in costs.walk(definition)
        if node.get("kind") == "CallExpr" and costs.callee(node) == "io_write"
    }
    assert found
    assert not found & set(VOICE_REGS)


@pytest.mark.parametrize("translation", FUZZ, indirect=True)
def test_functions(player):
    """No more functions than init, play and the voice routine."""
    style, _, unit = player
    ideal = IDEAL_FUNCTIONS + EXTRA_FUNCTIONS.get(style, 0)
    routines = set(unit.info["provenance"]["functions"])
    assert "cgen_play" in routines
    routines.add("tune_init")
    assert routines <= emitmetrics.spans(unit.text).keys()
    assert len(routines) <= ideal


@pytest.mark.parametrize("translation", FUZZ, indirect=True)
def test_structured(player):
    """A structured body has no goto statements in the emitted C."""
    _, _, unit = player
    assert "goto " not in unit.text
    assert all(
        not f["transfers"] for f in unit.info["provenance"]["functions"].values()
    )


@pytest.mark.parametrize("translation", FUZZ, indirect=True)
def test_relocated(player):
    """The player assembled at another origin generates the same code
    (:func:`transliterate.code`)."""
    style, seed, unit = player
    text = fuzzplayer.player(style, seed)
    psid = assemble(text.replace("ADDR = $1000", f"ADDR = ${RELOC:04x}"))[0]
    assert code(transliterate(psid, "gen.h")[0]) == code(unit.text)


def test_cli(tmp_path):
    """The CLI writes ACME source the assembler accepts."""
    out = tmp_path / "p.asm"
    fuzzplayer.main(["smc", "1", str(out)])
    assert "s0f" in out.read_text(encoding="ascii")
    subprocess.run(["jennings-acme", "-o", tmp_path / "p.sid", out], check=True)
