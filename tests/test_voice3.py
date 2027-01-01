"""Players that read voice 3's oscillator and envelope, lifted over every call
(docs/scope.md, *Reads of voice 3*)."""

import json

import pytest
from jennings.assembler import Assembler
from jennings.devices.mpu6502 import MPU
from pypsid import write_psid

from sidlifter import (
    liftcheck,
    sidtrace,
    transliterate,
)

INIT, FRAMES = 0x1000, 200
#: A read stored, one kept to the next call, one picking a side and one of no use.
PLAY = """LDA $1100
STA $D400
LDA $D41C
STA $1100
LDX $D41B
LDA $D41B
AND #$0F
STA $D401
LDA $D41B
BMI $1020
INC $1101
LDA $1101
STA $D418
RTS"""
#: A read that picks the byte loaded.
INDEX = "LDA $D41B\nAND #$03\nTAX\nLDA $1100,X\nSTA $D401\nRTS"


def _psid(play):
    """A PSID of `play` at `INIT` + 1 after an init that returns."""
    code, asm = [0x60], Assembler(MPU())
    for line in play.split("\n"):
        code += asm.assemble(line, INIT + len(code))
    image = bytes(code).ljust(0x110, b"\0")
    return write_psid(load=INIT, init=INIT, play=INIT + 1, image=image)


@pytest.fixture(name="lifted", scope="module")
def fixture_lifted(tmp_path_factory):
    """`(psid, directory, prg)` of `PLAY` lifted and built."""
    psid, out = _psid(PLAY), tmp_path_factory.mktemp("voice3")
    liftcheck.lift(psid, out)
    return psid, out, transliterate.compile_prg(liftcheck.units(out))


def test_every_call_is_lifted_with_its_reads(lifted):
    """The build reads and writes as the original for any answers, but for the read of no use."""
    psid, out, prg = lifted
    reads = json.loads((out / "reads.json").read_text("utf-8"))
    dropped = sidtrace.read_dropped(out / "reads.json")
    assert dropped == [0x100D] and not reads["unsure"]
    assert "not the same values" in reads["claim"]
    for seed in range(3):
        args = psid, str(prg), FRAMES, 0, (), seed
        assert sidtrace.compare(*args, dropped=dropped)[2] is None
        assert sidtrace.compare(*args)[2] is not None


def test_an_index_from_a_read_is_refused():
    """A load placed by a read has no address any answer proves."""
    with pytest.raises(transliterate.runfacts.Unproven, match="D41B decides the load"):
        transliterate.transliterate(_psid(INDEX), "tune.h")
