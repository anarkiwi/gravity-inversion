"""The table layout option of sidlifter/transliterate.py, sidlifter/liftcheck.py and common.mk, and
sidlifter/tablecompare.py's comparison of a tune's lifts by layout."""

import json
import pathlib
import shutil
import subprocess

import pytest
from pypsid import write_psid

from sidlifter import (
    constructs,
    liftcheck,
    runscope,
    tablecompare,
    transliterate,
    tunetest,
)

#: An overrun site as deity-informant's ``Overrun.json`` gives it.
SITE = {
    "pc": 0x10E1,
    "store": False,
    "base": 0x139E,
    "past": [0x146E, 0x1470, 2],
    "reach": 0x1470,
    "extent": [0x139E, 0x145D],
}
EXTENTS = {
    "objects": [
        {"start": 0x139E, "end": 0x145E, "tables": [], "overruns": [SITE]},
        {"start": 0x1500, "end": 0x1510, "tables": [], "overruns": []},
    ],
    "diagnostics": [
        {"kind": "undeclared", "site": "R$10E1", "detail": "accesses past"}
    ],
}


def test_tables_arg_names_a_layout(tmp_path):
    """``detected`` (or nothing) is deity-informant's detection, ``none`` none, any other value
    the declared layout's JSON at that path."""
    assert transliterate.tables_arg(None) is None
    assert transliterate.tables_arg("detected") is None
    assert transliterate.tables_arg("none") == transliterate.NO_TABLES == "none"
    path = tmp_path / "t.json"
    path.write_text('{"tables": [{"start": 1, "end": 2}]}', encoding="utf-8")
    assert transliterate.tables_arg(str(path)) == {"tables": [{"start": 1, "end": 2}]}


@pytest.fixture(name="counter_psid")
def _counter_psid():
    """A counter and two return instructions suffice for option forwarding."""
    return write_psid(
        load=0x1000, init=0x1000, play=0x1001, image=bytes.fromhex("60ee002060")
    )


def _translate_spy(monkeypatch):
    """The keyword arguments of each ``cgen.translate`` call `transliterate` makes, its song
    states, facts and synthetic facts stubbed."""
    calls = []

    def translate(*_, **kw):
        calls.append(kw["translation"])
        return (
            {"t_cgen_play.c": "", "t_state.c": ""},
            "",
            {
                "provenance": {"functions": {}},
                "source_maps": {"t_cgen_play.c": {}},
                "memory": {},
                "state": {"fields": {}},
                "headers": {0: ""},
            },
        )

    monkeypatch.setattr(transliterate, "play_facts", lambda *_: "facts")
    monkeypatch.setattr(transliterate, "under", lambda *_: None)
    monkeypatch.setattr(transliterate, "play_synthetic", lambda *_, **__: "synthetic")
    monkeypatch.setattr(
        transliterate,
        "driven",
        lambda states, psid, variants, scope, facts: (0, states, facts),
    )
    monkeypatch.setattr(
        transliterate, "rom_view", lambda states, play, scope, facts: (states, facts)
    )
    monkeypatch.setattr(transliterate.cgen, "translate", translate)
    return calls


def test_transliterate_passes_the_layout(monkeypatch, counter_psid):
    """The lift takes the run facts, and the layout only where one is given, so detection
    keeps the lifter's default."""
    calls = _translate_spy(monkeypatch)
    transliterate.transliterate(counter_psid, "t.h", split=True)
    transliterate.transliterate(counter_psid, "t.h", split=True, tables="none")
    assert all(c.iterator for c in calls)
    assert [c.tables for c in calls] == [None, "none"]
    assert all(c.proof == "facts" and c.synthetic == "synthetic" for c in calls)


def test_transliterate_cli_takes_tables(monkeypatch, tmp_path, counter_psid):
    """``--tables`` reaches the lift as `tables_arg` reads it."""
    got = []

    def lift(*_, tables, **__):
        got.append(tables)
        info = {"traps": [], "headers": {0: ""}, "times": {}}
        return {"t_play.c": ""}, "", info | {"scope": runscope.Held("forever").json()}

    monkeypatch.setattr(transliterate, "lifts", lambda *a, **kw: [lift(*a, **kw)])
    psid = tmp_path / "t.sid"
    psid.write_bytes(counter_psid)
    for value in ("none", "detected"):
        assert (
            transliterate.main(
                [str(psid), str(tmp_path / "o"), "--header", "t.h", "--tables", value]
            )
            == 0
        )
    assert got == ["none", None]


def test_liftcheck_lift_writes_its_extents(monkeypatch, tmp_path):
    """liftcheck's lift takes the layout and writes the lift's extents beside its units."""
    got = []

    def lift(*_, tables, **__):
        got.append(tables)
        info = {"overruns": [], "starts": [], "extents": EXTENTS, "headers": {0: ""}}
        info["reads"] = {"dropped": []}
        return {"t_play.c": "void play(void) {}\n"}, "", info

    monkeypatch.setattr(transliterate, "transliterate", lift)
    assert liftcheck.lift(b"", tmp_path, "none") == (None, None, None)
    assert got == ["none"]
    assert json.loads((tmp_path / "extents.json").read_text("utf-8")) == EXTENTS


def test_liftcheck_cli_takes_tables(monkeypatch, tmp_path, counter_psid):
    """``liftcheck --tables`` lifts with that layout; the table and its verdict follow."""
    got = []
    ok = {
        "sidtrace": "OK",
        "orbit": "OK",
        "effects": "OK",
        "werror": "clean",
        "unbounded": 0,
        "noset": 0,
        "unmirrored": 0,
    }

    def check(*args, **kw):
        got.append((args[2], kw["tables"], kw["orbit_calls"]))
        return ok, {}

    monkeypatch.setattr(liftcheck, "check", check)
    psid = tmp_path / "t.sid"
    psid.write_bytes(counter_psid)
    args = [str(psid), str(tmp_path / "o"), "--frames", "5", "--tables", "none"]
    assert liftcheck.main(args) == 0
    assert got == [(5, "none", liftcheck.ORBIT_CALLS)]
    assert not liftcheck.passed({**ok, "orbit": "VIOLATED"})


def _fake_tune(tmp_path):
    """A tune directory including a copy of common.mk, its PSID and lifter present."""
    shutil.copy(constructs.ROOT / "common.mk", tmp_path)
    (tmp_path / "sidlifter").mkdir()
    (tmp_path / "sidlifter" / "transliterate.py").write_text("", encoding="ascii")
    (tmp_path / "sidlifter" / "reading.py").touch()
    tune = tunetest.fake_tune(tmp_path)
    return tune


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_make_passes_tables_to_the_lift(tmp_path):
    """``make TABLES=...`` lifts with ``--tables``; without it the lift has no option."""
    tune = _fake_tune(tmp_path)

    def lift(*extra):
        cmd = ["make", "-n", "build/gen/units", *extra]
        out = subprocess.run(
            cmd, cwd=tune, capture_output=True, text=True, check=True
        ).stdout
        lines = out.replace("\\\n", " ").splitlines()
        return next(
            line for line in lines if "-m sidlifter.transliterate" in line
        ).rstrip()

    assert lift("TABLES=decl.json").endswith("--tables decl.json")
    assert "--tables" not in lift()


def test_extents_summary_counts_sites_and_diagnostics():
    """A lift's extents give its objects, its overrun sites by instruction and its
    diagnostics; a lift with no detection none."""
    got = tablecompare.extents_summary(EXTENTS)
    assert (got["objects"], got["overruns"], got["diagnostics"]) == (2, 1, 1)
    assert got["sites"] == [SITE]
    none = tablecompare.extents_summary(None)
    assert none["objects"] == none["overruns"] == 0 and not none["sites"]


def test_site_and_report_lines():
    """An overrun site is its instruction, extent, the addresses past it and the last byte its
    index reaches; the report lays each measure out by mode, then each mode's sites."""
    assert tablecompare.site(SITE) == (
        "R$10E1 base $139E extent $139E..$145D past $146E..$1470 (2) reach $1470"
    )
    assert tablecompare.site({**SITE, "store": True}).startswith("W$10E1")
    got = {
        "detected": {"objects": 3, **tablecompare.extents_summary(EXTENTS)},
        "none": {"objects": 0, "sites": [], "why": []},
    }
    text = tablecompare.report("t", got).splitlines()
    assert text[:4] == ["### t", "", "| | detected | none |", "| --- | --- | --- |"]
    assert "| extent objects | 2 | 0 |" in text and "| gotos | - | - |" in text
    assert "- undeclared R$10E1: accesses past" in text
    assert f"- {tablecompare.site(SITE)}" in text


def test_tables_of_a_mode(monkeypatch):
    """``oracle`` is the tune's exported truth, any other mode `tables_arg`'s."""
    monkeypatch.setattr(tablecompare.tabletruth, "export", lambda tune: {"tune": tune})
    assert tablecompare.tables_of("t", "oracle") == {"tune": "t"}
    assert tablecompare.tables_of("t", "none") == "none"
    assert tablecompare.tables_of("t", "detected") is None


@pytest.mark.skipif(shutil.which("c-clearly") is None, reason="needs c-clearly")
def test_readability_weighs_opacity(monkeypatch, tmp_path):
    """The census of the one-file lift counts raw-memory and opaque names, opacity their sum
    weighted as the ratchet weighs it."""
    c = (
        "#include <stdint.h>\n"
        "uint8_t R0[4];\n"
        "uint8_t play(void) { return *(volatile uint8_t *)0xD418 + R0[2]; }\n"
    )
    monkeypatch.setattr(
        transliterate, "transliterate", lambda psid, header, tables: (c, "", {})
    )
    got = tablecompare.readability(b"", None, tmp_path, "t")
    weights = tablecompare.READABILITY["combine"]["opacity"]
    assert got["opacity"] == sum(w * got[k] for k, w in weights.items()) > 0
    assert (tmp_path / "t.c").read_text("utf-8") == c


@pytest.mark.local_library
def test_main_compares_each_mode(monkeypatch, tmp_path, capsys):
    """Each tune is lifted once per mode, the report printed and every measure written."""
    seen = []

    def check(_, out, frames, tables):
        seen.append(tables)
        pathlib.Path(out).mkdir(parents=True)
        ext = None if tables == "none" else EXTENTS
        (pathlib.Path(out) / "extents.json").write_text(json.dumps(ext), "utf-8")
        return {"sidtrace": f"OK {frames}"}, {}

    monkeypatch.setattr(tablecompare.liftcheck, "check", check)
    monkeypatch.setattr(tablecompare, "readability", lambda *_: {"raw-memory": 1})
    monkeypatch.setattr(tablecompare, "prg_bytes", lambda tune, lift: len(tune))
    out = tmp_path / "all.json"
    args = [
        "commando",
        "--modes",
        "detected,none",
        "--frames",
        "7",
        "--out",
        str(tmp_path),
    ]
    assert tablecompare.main([*args, "--json", str(out)]) == 0
    assert seen == [None, "none"]
    text = capsys.readouterr().out
    assert "| sidtrace | OK 7 | OK 7 |" in text and "| raw-memory | 1 | 1 |" in text
    assert "| PRG bytes | 8 | 8 |" in text
    got = json.loads(out.read_text("utf-8"))["commando"]
    assert got["detected"]["overruns"] == 1 and got["none"]["overruns"] == 0


def test_cflags_tune_reads_the_makefile():
    """A tune's own C flags are its Makefile's ``CFLAGS_TUNE``, none where it sets none."""
    makefile = (constructs.ROOT / "tunes" / "automatas" / "Makefile").read_text("utf-8")
    assert "CFLAGS_TUNE" in makefile
    assert tablecompare.cflags_tune("automatas") == ("-DFRAME_CIA",)
    assert not tablecompare.cflags_tune("commando")


def test_prg_bytes_builds_as_common_mk(monkeypatch, tmp_path):
    """The PRG is built from the lift's units with common.mk's warnings and the tune's flags;
    a failing build has no size."""
    seen = []

    def compile_prg(units, name, flags):
        seen.append((units, name, flags))
        if "-DFAIL" in flags:
            raise subprocess.CalledProcessError(1, "cc")
        prg = tmp_path / f"{name}.prg"
        prg.write_bytes(b"\x01\x08abc")
        return prg

    (tmp_path / "units").write_text(f"{tmp_path}/t_play.c\n", "utf-8")
    monkeypatch.setattr(tablecompare.transliterate, "compile_prg", compile_prg)
    monkeypatch.setattr(tablecompare, "cflags_tune", lambda tune: (f"-D{tune}",))
    assert tablecompare.prg_bytes("X", tmp_path) == 5
    assert seen == [([tmp_path / "t_play.c"], "prg", (*tablecompare.WARNINGS, "-DX"))]
    assert tablecompare.prg_bytes("FAIL", tmp_path) is None
