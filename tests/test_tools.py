"""Tests for play coverage, sidlifter/survey.py, sidlifter/sizes.py, sidlifter/owners.py and
sidlifter/lifterstamp.py."""

from itertools import takewhile
import hashlib
import json
import os
import subprocess
import shutil

import dejennings as dj
import pytest

from jennings_handler import playcoverage as disasm
from sidlifter import (
    lifterstamp,
    mos,
    mutate,
    owners,
    sidtrace,
    sizes,
    survey,
    transliterate,
    tunetest,
    constructs,
)
from sidlifter.csyntax import HEX


def _listing(text):
    """``(address, rest)`` of each line of a dejennings listing that has an address."""
    rows = (line.partition("  ") for line in text.splitlines())
    return [(at, row) for at, _, row in rows if len(at) == 4 and HEX.issuperset(at)]


def _listing_bytes(text):
    """Address -> byte from the hex columns of a dejennings listing."""
    out = {}
    for at, row in _listing(text):
        _, data, values = row.partition(".byte ")
        cells = values.split(",") if data else row.split(" ")
        held = takewhile(lambda b: len(b) == 2, (b.strip().strip("$") for b in cells))
        out |= {int(at, 16) + k: int(b, 16) for k, b in enumerate(held)}
    return out


def test_disasm_covers_image(sample_psid):
    """The listing includes the entire payload and all executed PCs."""
    load, _, play, image = sidtrace.psid_parts(sample_psid)
    lst = disasm.listing(sample_psid, 200)
    shown = _listing_bytes(dj.text(lst))
    assert all(shown[load + k] == b for k, b in enumerate(image))
    assert lst.line_of(play) is not None
    assert all(lst.line_of(pc) is not None for pc in survey.executed(sample_psid, 200))


def test_survey(sample_psid, tmp_path, capsys, monkeypatch):
    """Tunes are ranked by unique PCs; non-PSID files are skipped."""
    good, bad = tmp_path / "a.sid", tmp_path / "b.sid"
    good.write_bytes(sample_psid)
    bad.write_bytes(b"RSID" + bytes(0x80))
    pcs, _, frames = survey.coverage(sample_psid, 20)
    assert pcs > 100 and frames == 20
    monkeypatch.setattr("sys.stdin", [f"{good}\n", f"{bad}\n"])
    survey.main(["--frames", "20", "--jobs", "2"])
    rows = capsys.readouterr().out.splitlines()
    assert rows[0] == "path,pcs,cycles,frames" and rows[1].startswith(str(good))
    assert len(rows) == 2


def test_survey_hvsc(sample_psid, tmp_path):
    """With an HVSC root, each tune plays its song length in play calls."""
    (tmp_path / "DOCUMENTS").mkdir()
    (tmp_path / "DOCUMENTS" / "Songlengths.md5").write_text(
        f"{hashlib.md5(sample_psid).hexdigest()}=0:01\n", encoding="latin-1"
    )
    sid = tmp_path / "a.sid"
    sid.write_bytes(sample_psid)
    calls = survey._job(str(sid), str(tmp_path))[1][2]  # pylint: disable=W0212
    assert calls == sidtrace.song_calls(sample_psid, 0, tmp_path) == 50


def test_disasm_songs(sample_psid):
    """The merged listing covers both shorter and longer observations."""

    def code(text):
        return {at for at, row in _listing(text) if ".byte" not in row}

    merged = code(dj.text(disasm.listing(sample_psid, 100, 0)))
    assert code(dj.text(disasm.listing(sample_psid, 50, 0))) <= merged
    assert merged == code(dj.text(disasm.listing(sample_psid, [50, 100], [0, 0])))


def test_one_way(sample_psid):
    """One-way branches name their untaken target, and shrink with longer runs."""
    short = disasm.coverage(sample_psid, 5)
    gaps = disasm.one_way(sample_psid, short)
    assert gaps and all(short.flags[pc] for pc, _ in gaps)
    longer = disasm.coverage(sample_psid, 400)
    longer |= short
    assert disasm.one_way(sample_psid, longer) < gaps


def test_mutate(tmp_path, capsys):
    """Mutants the command passes survive; the source is restored."""
    src = tmp_path / "s.c"
    src.write_text("a = 1;\n", encoding="utf-8")
    edits = tmp_path / "e.json"
    edits.write_text(json.dumps([["1", "2"], ["a", "b"]]), encoding="utf-8")
    assert mutate.main([str(src), str(edits), "grep", "-q", "= 1", str(src)]) == 1
    assert "SURVIVED 1: 'a' -> 'b'" in capsys.readouterr().out
    assert src.read_text(encoding="utf-8") == "a = 1;\n"
    with pytest.raises(AssertionError):
        list(mutate.mutants("aa", [["a", "b"]]))


def test_mutate_apply():
    """Edits apply together, in order, each to a unique occurrence."""
    assert (
        mutate.apply("a = 1;", [["1", "2"], ["a", "b"], ["= 2", "+= 2"]]) == "b += 2;"
    )
    with pytest.raises(AssertionError):
        mutate.apply("a = 1;", [["1", "a"], ["a", "b"]])


@pytest.mark.local_library
def test_sizes(tmp_path, capsys):
    """An empty player's code is the runtime alone; the CLI reports a built PRG beside its
    original's instruction bytes, which lie inside its image."""
    src = tmp_path / "empty.c"
    src.write_text(
        '#include "driver.h"\nvoid tune_init(uint8_t s) { (void)s; }\n'
        "void tune_play(void) {}\n",
        encoding="ascii",
    )
    driver = constructs.ROOT / "sidlifter" / "c64"
    subprocess.run(
        mos.command(f"-I{driver}", "-o")
        + [tmp_path / "empty.prg", src, driver / "driver.c"],
        check=True,
    )
    elf = tmp_path / "empty.prg.elf"
    runtime = sizes.sections(elf)[0][".text"]
    assert sizes.usage(elf, runtime)[0] == 0
    hand = constructs.ROOT / "tunes" / "commando" / "build" / "commando.prg.elf"
    assert sizes.main(["commando", str(hand), "--runtime", str(runtime)]) == 0
    out = capsys.readouterr().out
    insns = int(out.partition(" instruction bytes")[0].rpartition("original ")[2])
    image = sidtrace.psid_parts(
        (constructs.ROOT / constructs.load("commando")["psid"]).read_bytes()
    )[3]
    assert 0 < insns < len(image)


def test_code_of_generated_c():
    """The code of generated C names its constant tables by first use and elides their data;
    other code, literals included, is kept."""
    c = (
        "static const uint8_t table_1850[] = {1, 2};\n"
        "static const uint8_t table_1850_1857[] = {3};\n"
        "x = table_1850_1857[i] + table_1850[0x10];\n"
    )
    moved = c.replace("1850", "2850").replace("{1, 2}", "{9, 9}")
    assert (
        transliterate.code(c)
        == transliterate.code(moved)
        == (
            "static const uint8_t table0[] = {};\n"
            "static const uint8_t table1[] = {};\n"
            "x = table1[i] + table0[0x10];\n"
        )
    )
    assert transliterate.code({"b.c": "y", "a.c": c}) == transliterate.code(c) + "y"
    assert transliterate.code(c) != transliterate.code(c.replace("0x10", "0x11"))


def test_code_relocated_state():
    """Only the addresses of state aliases may change during relocation."""
    code = transliterate.code
    source = (
        "#define counter_1000 (mlir_state.memory_0)\n"
        "#define counter_1001 (mlir_state.memory_1)\n"
        "#define limit_1000 5\n"
        "counter_1000 += counter_1001 + limit_1000;\n"
    )
    moved = source.replace("counter_1000", "counter_ffff").replace(
        "counter_1001", "counter_0000"
    )
    assert code(source) == code(moved)
    assert code(source) != code(moved.replace("memory_1", "memory_0"))
    assert code(source) != code(moved.replace("limit_1000", "limit_ffff"))


def test_code_relocated_registers():
    """A relocated register keeps its role, relative PC and distinct uses."""
    code = transliterate.code
    source = """uint8_t reg_x_1000;
#define reg_a_2000 (mlir_state.memory_0)
void f(void) {
    extern uint8_t reg_x_2001;
    uint8_t reg_y_1002, reg_fake_1003;
    uint8_t reg_a_1005_1 = reg_x_1000;
    reg_y_1002 = reg_a_1005_1 + 0x1002;
}
"""
    moved = source.replace("reg_y_1002", "reg_y_fffe").replace("reg_a_1005", "reg_a_1")
    assert code(source) == code(moved)
    for old, new in (
        ("reg_x_1000", "reg_x_2000"),
        ("reg_x_2001", "reg_x_3001"),
        ("reg_a_2000", "reg_a_3000"),
        ("reg_fake_1003", "reg_fake_2003"),
        ("reg_y_fffe", "reg_x_fffe"),
        ("reg_a_1_1", "reg_a_2_1"),
        ("reg_a_1_1", "reg_a_1_2"),
        ("0x1002", "0x2002"),
    ):
        assert code(source) != code(moved.replace(old, new))


def test_code_relocated_view_locals():
    """Views and their local temporaries move together unless a caller named them."""
    source = """#define cursor_1234 (mlir_state.memory_0)
void f(void) {
    uint8_t cursor_1234_1 = cursor_1234;
    uint8_t next_cursor_1234 = ++cursor_1234;
}
"""
    moved = source.replace("1234", "2345")
    assert transliterate.code(source) == transliterate.code(moved)
    assert transliterate.code(source) != transliterate.code(moved.replace("++", "--"))
    layout = {"views": {"cursor_1234": 1}, "storage": {"memory_1": "table_4321"}}
    source += "const uint8_t table_4321[] = {5};\n"
    assert transliterate.code(source, layout=layout) == source


def test_lifter_stamp(tmp_path):
    """common.mk regenerates a tune's C when the lifter's identity changes, not otherwise."""
    assert lifterstamp.identity((("jennings", "jennings"),)).startswith("jennings ")
    tools = tmp_path / "sidlifter"
    tools.mkdir()
    (tools / "__init__.py").touch()
    shutil.copy(constructs.ROOT / "common.mk", tmp_path)
    shutil.copy(constructs.ROOT / "sidlifter" / "lifterstamp.py", tools)
    shutil.copytree(constructs.ROOT / "sidlifter" / "c64host", tools / "c64host")
    (tools / "reading.py").touch()
    (tools / "transliterate.py").write_text(
        "import os, sys\n"
        "os.makedirs(sys.argv[2], exist_ok=True)\n"
        "for p in (sys.argv[4], 'cgen_trap.c', 't_play.c'):\n"
        "    open(os.path.join(sys.argv[2], p), 'w').close()\n"
        "open(sys.argv[6], 'w').write(os.path.join(sys.argv[2], 't_play.c'))\n"
        "open(sys.argv[sys.argv.index('--overruns') + 1], 'w').write('[]')\n"
        "open(sys.argv[sys.argv.index('--song-data') + 1], 'w').write('null')\n"
        "open(sys.argv[sys.argv.index('--reads') + 1], 'w').write('{}')\n"
        "open('lifts', 'a').write('.')\n",
        encoding="ascii",
    )
    tune = tunetest.fake_tune(tmp_path)
    stamp = tune / "build" / "lifter.stamp"
    # The identity as make's PY (the package, then the caller's PYTHONPATH) imports the packages.
    path = ":".join(filter(None, (str(tmp_path), os.environ.get("PYTHONPATH"))))
    made = subprocess.run(
        [
            "python3",
            "-c",
            "from sidlifter import lifterstamp; print(end=lifterstamp.identity())",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    def lifts():
        subprocess.run(["make", "-s", "build/gen/units"], cwd=tune, check=True)
        return len((tune / "lifts").read_text())

    assert lifts() == 1
    assert stamp.read_text() == made
    assert lifts() == 1
    stamp.write_text("deity-informant 0\n")
    os.utime(stamp, ns=(0, 0))
    assert lifts() == 2
    assert stamp.read_text() == made
    assert lifts() == 2
    assert not lifterstamp.write(stamp, made)
    lifterstamp.main([str(tmp_path / "s" / "lifter.stamp")])
    assert (tmp_path / "s" / "lifter.stamp").read_text() == lifterstamp.identity()


def test_lifter_stamp_follows_sources(tmp_path, monkeypatch):
    """Changing the imported package's code or a machine profile changes its identity."""
    pkg = tmp_path / "lifterpkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("X = 1\n", encoding="ascii")
    profile = pkg / "data" / "c64.json"
    profile.parent.mkdir()
    profile.write_text('{"fixed": []}', encoding="ascii")
    monkeypatch.syspath_prepend(str(tmp_path))
    root, original = lifterstamp.digest("lifterpkg")
    assert root == pkg.resolve()
    (pkg / "__init__.py").write_text("X = 2\n", encoding="ascii")
    _, code = lifterstamp.digest("lifterpkg")
    assert code != original
    profile.write_text('{"fixed": ["CPU_PORT"]}', encoding="ascii")
    _, changed = lifterstamp.digest("lifterpkg")
    assert changed != code
    (pkg / "notes.txt").write_text("x", encoding="ascii")
    assert lifterstamp.digest("lifterpkg")[1] == changed


def test_opclass():
    """Opcodes fall in the classes of byte ownership by mnemonic and addressing mode."""
    cases = {
        0xAD: "load/store",
        0x69: "ALU",
        0xD0: "branch",
        0x20: "branch",
        0xB1: "indirect",
    }
    cases.update(
        {
            0x81: "indirect",
            0xAA: "other",
            0x48: "other",
            0xC6: "ALU",
            0x8F: "load/store",
        }
    )
    assert {op: owners.opclass(op) for op in cases} == cases


@pytest.mark.local_library
def test_ownership(tmp_path, capsys):
    """Every byte of a translation is an instruction class's or an artifact's; the CLI prints
    a row."""
    r = owners.ownership("commando", tmp_path / "commando")
    classes = sum(b for b, _ in r["classes"].values())
    assert r["total"] == classes + sum(r["artifacts"].values()) > r["original"] > 0
    assert set(r["artifacts"]) <= {*owners.ARTIFACTS, "unmarked"}
    assert r["hand"] > 0
    assert (
        all(n <= b for b, n in r["classes"].values()) and r["classes"]["load/store"][1]
    )
    assert owners.main(["commando", "--out", str(tmp_path)]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert rows[0].startswith("| Tune |") and rows[2].startswith("| Commando |")
