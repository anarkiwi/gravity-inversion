"""Timed translations of interrupt-driven machine-code SIDs."""

import hashlib
import json
import os
import pathlib
import subprocess
import sys

import pytest
from deity_informant_6502.isa import OPCODES
from pypsid import write_psid
from vagrant_moses.machine import Machine

from sidlifter import (
    interrupt_lift,
    runscope,
    transliterate,
)


def _tune(kind="RSID", songs=1, setup="", more=""):
    # Install CINV and a raster IRQ. Change the immediate operand on each visit.
    init = bytes.fromhex(
        f"78 a9308d1403 a9108d1503 a97f8d0ddc ad0ddc a9018d1ad0 {setup} 58 60"
    )
    irq = bytes.fromhex("ee3410 a900 8d00d4 0e19d0 4c81ea")
    return write_psid(
        load=0x1000,
        init=0x1000,
        play=0,
        image=(init.ljust(48, b"\xea") + irq).ljust(96, b"\xea") + bytes.fromhex(more),
        name="irq",
        kind=kind,
        embed_load=True,
        songs=songs,
    )


def test_instruction_semantics(tmp_path):
    """Compare one scheduled instruction for every opcode, including changed code."""
    header = "sites.h"
    lib = tmp_path / "sites.so"
    unit = tmp_path / "sites.c"
    (tmp_path / header).write_text(interrupt_lift.ABI)
    unit.write_text(interrupt_lift.source({0x2000: OPCODES}, header))
    subprocess.run(["cc", "-std=c11", "-shared", "-fPIC", unit, "-o", lib], check=True)
    initial = Machine()
    for p in (0x24, 0xCB):
        for opcode in OPCODES:
            m = initial.clone()
            m.ram[0x2000:0x2003] = bytes([opcode, 0xFE, 0x30])
            m.ram[0xFE:0x100] = b"\xfe\x40"
            m.ram[0x3101] = 0x91
            m.ram[0x101:0x104] = b"\x77\xaa\x10"
            m.reset(0x2000)
            m.mpu.a, m.mpu.x, m.mpu.y, m.mpu.sp, m.mpu.p = 0x59, 3, 4, 0, p
            m.run(m.cycle + 1, boundary=True)
            other = m.clone()
            limit = m.cycle + 1
            m.run(limit, boundary=True)
            other.run(limit, boundary=True, translation=lib)
            assert (
                m.cycle == other.cycle
                and m.canonical_state() == other.canonical_state()
            ), (opcode, p)


def test_lift_cli(tmp_path, capsys):
    """A self-modifying IRQ emits one volume write at boot and a write per handler."""
    path = tmp_path / "irq.sid"
    path.write_bytes(_tune())
    out = tmp_path / "out"
    assert (
        transliterate.main(
            [
                str(path),
                str(out),
                "--header",
                "irq.h",
                "--verify-interrupts",
                "--calls",
                "5",
            ]
        )
        == 0
    )
    assert "6 timed SID writes matched" in capsys.readouterr().out
    assert json.loads((out / "interrupts.json").read_text())["cycles"]["1"] > 0


def test_shared_sites(tmp_path):
    """All songs use one translation and a missing site must stop the machine."""
    raw = _tune("PSID", 2)
    info_path = tmp_path / "info.json"
    keep = {}
    text, header, info = transliterate.transliterate(
        raw, "a.h", scope=runscope.Asked(calls=(3, 4)), keep=keep, info_path=info_path
    )
    assert set(info["cycles"]) == {1, 2} and 0x1030 in keep["fetches"]
    assert info["cycles"][1] < info["cycles"][2]
    paths = transliterate.write(tmp_path, text, header, "a.h")
    assert interrupt_lift.verify(raw, paths, info, tmp_path / "a.so") == {1: 4, 2: 5}
    bad = text.replace("case 0x1030:", "case 0xdead:")
    paths = transliterate.write(tmp_path, bad, header, "a.h")
    with pytest.raises(RuntimeError, match="untranslated opcode"):
        interrupt_lift.verify(raw, paths, info, tmp_path / "bad.so")


def test_a_song_is_run_for_its_documented_seconds(tmp_path):
    """A tune that plays from the raster after 256 samples from a fast timer NMI is run for
    its seconds, not for as many frames as the timer would make calls."""
    sample = "48 ad0ddd a90f 8d18d4 ce0011 d005 a97f 8d0ddd 68 40"
    timer = "a9008d0011 a9608d1803 a9108d1903 a9008d04dd a9028d05dd a9818d0ddd a9118d0edd 60"
    raw = _tune(setup="207510", more=sample + timer)
    listed = tmp_path / runscope.LISTED
    listed.parent.mkdir()
    listed.write_text(f"[Database]\n{hashlib.md5(raw).hexdigest()}=0:02.500\n")
    assert runscope.documented(raw, 0, tmp_path) > 1000
    assert runscope.seconds(raw, 0, tmp_path) == 2.5
    assert runscope.seconds(raw, 1, tmp_path) is None
    asked = runscope.Asked(hvsc=tmp_path)
    _, _, info = interrupt_lift.translate(
        raw, "a.h", False, asked, None, info_path=None
    )
    assert info["cycles"] == {1: round(2.5 * 985248)}
    assert info["scope"]["mode"] == "length" and 120 <= info["scope"]["calls"][0] <= 126
    assert info["scope"]["why"] == f"Songlengths.md5 under {tmp_path}"


def test_unsupported_scope(tmp_path):
    """Reject unbounded execution and unsupported combinations before lifting."""
    with pytest.raises(ValueError, match="bounded"):
        transliterate.transliterate(
            _tune(), "t.h", scope=runscope.Asked(mode="forever")
        )
    with pytest.raises(ValueError, match="unlisted"):
        transliterate.transliterate(_tune(), "t.h", scope=runscope.Asked(hvsc=tmp_path))
    with pytest.raises(ValueError, match="variants"):
        transliterate.transliterate(_tune(), "t.h", variants=[_tune()])


@pytest.mark.slow
@pytest.mark.local_library
def test_soundmonitor(tmp_path):
    """Run the documented Soundmonitor tune through both execution engines."""
    if not os.getenv("HVSC_ROOT"):
        pytest.skip("set HVSC_ROOT to C64Music")
    path = pathlib.Path(os.environ["HVSC_ROOT"]) / "DEMOS/0-9/3_Oversample.sid"
    assert (
        transliterate.main(
            [str(path), str(tmp_path), "--header", "sound.h", "--verify-interrupts"]
        )
        == 0
    )


def test_a_lift_and_its_replay_start_from_one_cache(tmp_path):
    """The machine a replay boots takes its power-on RAM from where the recorder's did."""
    tune = tmp_path / "t.sid"
    tune.write_bytes(_tune())
    code = """
import pathlib, sys
from sidlifter import interrupt_lift, transliterate
from jennings_handler import interrupt
from pysidtracker.testing import default_cache
lift = default_cache()
from sidlifter.recovery import irqrun
seen = []
interrupt.verify_translation = lambda *_: seen.append(default_cache()) or 0
irqrun.run("a.so", sys.argv[1], {1: 1})
assert seen == [lift] and lift.is_absolute(), (lift, seen)
"""
    env = {k: v for k, v in os.environ.items() if k != "PYSID_TUNECACHE"}
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    subprocess.run(
        [sys.executable, "-c", code, tune], cwd=tmp_path, env=env, check=True
    )
