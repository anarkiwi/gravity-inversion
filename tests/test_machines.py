"""Machine state, scheduling, source evidence and independent replay."""

import ctypes
import json
import os
import subprocess

from jennings.acme import assemble
import numpy as np
from pypsid import write_psid
import pytest

from sidlifter import (
    eventlog,
    fuzzplayer,
    machinecheck,
    machines,
    tunetest,
)

PLAYER = """#include <stdint.h>
#include "gen.h"
uint8_t V0_f00[3], tick, delta, scratch;
static uint8_t rows[4] = {DATA};
uint8_t sid[25];
static void io_write(uint16_t reg,uint8_t v) { sid[reg-0xD400]=v; }
static void voice(uint8_t k) {
    switch (tick & 3) {
    case 1: delta++; break;
    case 2: delta = 4; break;
    default: break;
    }
    uint8_t idx=k;
    scratch=rows[V0_f00[idx++]&3];
    if (tick) V0_f00[k] = V0_f00[k] + delta + idx;
    if ((tick = tick + 1, tick & 1))
        io_write(0xD400 + 7*k,scratch);
    io_write(0xD418, V0_f00[k] ^ delta);
}
void cgen_play(void) { voice(0); voice(1); voice(2); }
"""


def _trace(path):
    lib = path.with_suffix(".so")
    subprocess.run(
        [os.environ.get("HOSTCC", "cc"), "-shared", "-fPIC", "-O2", path, "-o", lib],
        check=True,
    )
    loaded = ctypes.CDLL(str(lib))
    output = (ctypes.c_uint8 * 25).in_dll(loaded, "sid")
    results = []
    for _ in range(101):
        loaded.cgen_play()
        results.append(bytes(output))
    return results


def test_outline(tmp_path):
    """A position and delta shared by a SID write, and an update in a comma condition."""
    source = tunetest.write_c(tmp_path, PLAYER)
    header = source.with_suffix(".h")
    header.write_text("#define DATA 1,2,3,4\n", encoding="ascii")
    out = tmp_path / "steps"
    report, _ = machines.extract(source, out)
    result = out / "machines.c"
    assert _trace(result) == _trace(source)
    assert report["effects"]["shared"] > 0
    controls = [s for s in report["scheduler"] if s["kind"] == "SwitchStmt"]
    assert len(controls) == 1 and controls[0]["candidates"]
    assert report["assigned"] == report["total"] - report["statements"]["unknown"]
    assert any(3 in m["instances"].values() for m in report["families"].values())
    ts = [t for step in report["steps"].values() for t in step["transitions"]]
    assert {t["kind"] for t in ts} >= {"write", "step", "modulate", "restart", "load"}
    assert any(t["conditions"] == ["tick"] and t["guard"] for t in ts)
    assert "step_shared_" in result.read_text(encoding="ascii")
    header.write_text("#define DATA 4,3,2,1\n", encoding="ascii")
    args = [
        str(tmp_path / "other"),
        str(source),
        "--order",
        "--same-player",
        str(out / "machines.json"),
    ]
    assert machines.main(args) == 0
    assert _trace(tmp_path / "other" / "machines.c") != _trace(result)
    source.write_text(PLAYER.replace("delta = 4", "delta = 5"), encoding="ascii")
    with pytest.raises(SystemExit):
        machines.main(args)
    with pytest.raises(SystemExit):
        machines.main(args + ["--frames", "5"])
    with pytest.raises(ValueError, match="source and output"):
        machines.extract(result, out)


def test_a_step_the_scheduler_reads(tmp_path):
    """A counter stepped in the condition that tests it, and a sum a local keeps, are steps that
    give their value; an update inside another effect stays a part of it."""
    code = PLAYER.replace(
        "uint8_t idx=k;", "uint8_t idx=k, sum = acc[k] += 3;"
    ).replace("(tick = tick + 1, tick & 1)", "--held[k] == 0")
    code = code.replace("scratch;", "scratch, held[3] = {1, 2, 3}, acc[3];").replace(
        "V0_f00[k] ^ delta", "V0_f00[k] ^ delta ^ sum ^ ++tick"
    )
    source = tunetest.write_c(tmp_path, code)
    source.with_suffix(".h").write_text("#define DATA 1,2,3,4\n", encoding="ascii")
    out = tmp_path / "steps"
    machines.extract(source, out)
    result = (out / "machines.c").read_text(encoding="ascii")
    assert _trace(out / "machines.c") == _trace(source)
    assert "return --(*" in result and "] += 3;" in result
    assert "if (step_" in result and "sum = step_" in result


@pytest.mark.parametrize("volatile", [False, True])
def test_psid(tmp_path, volatile):
    """A synthetic tracker or a player reading the border with dead flags."""
    if volatile:
        psid = write_psid(
            load=0x1000,
            init=0x1000,
            play=0x1001,
            image=bytes.fromhex("60 2c20d0 ee0020 ad0020 8d00d4 60"),
        )
    else:
        psid, _ = assemble(fuzzplayer.player("loop", 42, seq="direct"))
    path = tmp_path / "test.sid"
    path.write_bytes(psid)
    out = tmp_path / "check"
    assert machines.main([str(out), str(path), "--frames", "50"]) == 0
    row = json.loads((out / "trace.json").read_text(encoding="utf8"))
    assert row["frames"] == 50
    if volatile:
        assert sum(row["writes"].values()) == 50
    else:
        assert sum(row["reads"].values()) > 0
        assert sum(row["writes"].values()) > 0
    assert (out / "machines.prg").is_file()


def test_mismatch():
    """Independent failures for a lost read, wrong SID value and an unowned output."""
    rec = np.zeros(2, eventlog.REC)
    rec["kind"] = [eventlog.READ, eventlog.SIDW]
    with pytest.raises(ValueError, match="song reads"):
        machinecheck.compare_events(rec, rec[1:], [])
    with pytest.raises(ValueError, match="PSID"):
        machinecheck.compare_events(rec, rec, [[(0, 1)]])
    with pytest.raises(ValueError, match="interleaved"):
        machinecheck.compare_events(rec, rec[::-1], [[(0, 0)]])
    with pytest.raises(ValueError, match="outside"):
        machinecheck.owners(rec, [("bad", 1, 2)], {})


def test_local_reaching_defs(tmp_path):
    """Disjoint assignments of the same scratch local feed different state families."""
    code = """#include <stdint.h>
void io_write(uint16_t,uint8_t);
uint8_t phase, gate;
void cgen_play(uint8_t a) {
  (void)a;
  uint8_t scratch;
  scratch = phase + 1;
  phase = scratch;
  io_write(0xD400,phase);
  scratch = gate + 2;
  gate = scratch;
  io_write(0xD404,gate);
}
"""
    report, _ = machines.extract(tunetest.write_c(tmp_path, code), tmp_path)
    by_line = {s["line"]: s["candidates"] for s in report["scheduler"]}
    families = {v["cells"][0]: k for k, v in report["families"].items()}
    assert by_line[5] == []
    assert by_line[7] == [families["phase+0"]]
    assert by_line[10] == [families["gate+0"]]
    assert set(by_line[6]) == set(families.values())


def test_table_distinct_from_position(tmp_path):
    """Following a table back to its position must not merge it with writable state."""
    code = """#include <stdint.h>
uint8_t pos;
const uint8_t order[4]={2,0,3,1};
void cgen_play(void) { pos=order[pos&3]; }
"""
    report, _ = machines.extract(tunetest.write_c(tmp_path, code), tmp_path)
    (family,) = report["families"].values()
    assert family["tables"] == ["order+0"] and family["cells"] == ["pos+0"]


def test_status_entry(tmp_path):
    """A carry-dependent play uses the same entry flags in both native and PRG hosts."""
    psid = write_psid(
        load=0x1000, init=0x1000, play=0x1001, image=bytes.fromhex("60 6901 8d00d4 60")
    )
    machines.check(psid, tmp_path, 3)
    row = json.loads((tmp_path / "trace.json").read_text(encoding="utf8"))
    assert row["sid_writes"] == 3


def test_index_arithmetic(tmp_path):
    """Arithmetic on an address does not advance the indexed value."""
    code = """#include <stdint.h>
uint8_t flags[3];
void cgen_play(uint8_t a) { flags[a+1]=flags[a+1]^1; }
"""
    report, _ = machines.extract(tunetest.write_c(tmp_path, code), tmp_path)
    assert len(report["steps"]) == 1
    step = next(iter(report["steps"].values()))
    assert step["transitions"][0]["kind"] == "update"


@pytest.mark.parametrize("name", ["table", "O0_1"])
def test_packed_song_origins(tmp_path, name):
    """A song-specific packed offset must resolve to the original address."""
    code = """#include <stdint.h>
#include "gen.h"
uint8_t pos;
const uint8_t B0[8]={2,0,3,1,2,0,3,1};
void cgen_play(void) { pos=table[pos&3]; }
"""
    source = tunetest.write_c(tmp_path, code.replace("table", name))
    reports = []
    for pos, size in ((0, 4), (4, 4), (0, 0)):
        addr = 0x2100 + (pos if name == "O0_1" else 0)
        source.with_suffix(".h").write_text(
            f"#define B0_ORG 0x1000\n#define {name}_LEN {size}\n"
            f"#define {name}_ORG 0x{addr:X}\n#define {name} (B0 + {pos})\n",
            encoding="ascii",
        )
        reports.append(machines.extract(source, tmp_path)[0])
    assert reports[0] == reports[1] == reports[2]
    assert next(iter(reports[0]["families"].values()))["tables"] == [
        "$2100" if name == "table" else name
    ]
