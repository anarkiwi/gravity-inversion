"""Tests for sidlifter/liftcheck.py on the sample PSID's lift."""

import json
import shutil

import numpy as np
import pytest
from deity_informant_6502.isa import OPCODES

from sidlifter import (
    csyntax,
    liftcheck,
    sidtrace,
    survey,
    transliterate,
)
from sidlifter.recovery.traversal import walk

FRAMES = 120
PROBE = """
int liftcheck_probe(int n) {
    if (n) goto done;
    n = 2;
done:
    return n;
}
"""


@pytest.fixture(scope="module", name="lifted")
def _lifted(sample_psid, tmp_path_factory):
    """(directory, unbounded counts (all, no set) and unmirrored stores, measures) of the
    sample PSID's lift."""
    d = tmp_path_factory.mktemp("lift")
    n = liftcheck.lift(sample_psid, d)
    return d, n, liftcheck.measure(d, sample_psid, FRAMES)


def test_lift_measures(lifted):
    """The lift builds clean, mirrors every store it must, replays exactly, and its gotos are
    the play units' own."""
    d, n, got = lifted
    assert got["werror"] == "clean"
    assert got["sidtrace"].startswith(f"OK {FRAMES} frames")
    if n[0] is not None:
        found = json.loads((d / "unbounded.json").read_text("utf-8"))
        assert n[:2] == (len(found), sum(why == "no set" for _, why, *_ in found))
    assert n[2] in (None, 0)
    play = liftcheck.play_units(liftcheck.units(d))
    assert play and all(p.name.endswith(liftcheck.PLAY) for p in play)
    text = "".join(p.read_text("utf-8") for p in play)
    tree = csyntax.PARSER.parse(text.encode())
    assert got["goto"] == sum(
        node.type == "goto_statement" for node in walk(tree.root_node)
    )
    assert got["cognitive"] > 0


def test_hand_differences(lifted, sample_psid, tmp_path):
    """A rewrite with one more goto scores it; one that warns fails -Werror but still runs."""
    d, _, got = lifted
    hand = tmp_path / "hand"
    shutil.copytree(d, hand)
    (hand / "units").unlink()
    play = next(p for p in hand.glob("*_play.c"))
    play.write_text(play.read_text("utf-8") + PROBE, "utf-8")
    more = liftcheck.measure(hand, sample_psid, FRAMES)
    assert more["goto"] == got["goto"] + 1
    assert more["cognitive"] > got["cognitive"]
    assert more["werror"] == "clean"
    play.write_text(play.read_text("utf-8") + "int liftcheck_warn(int u) { int x; }\n")
    assert liftcheck.measure(hand, sample_psid, FRAMES)["werror"] == "FAILS"


def test_replay_mismatch(lifted, sample_psid):
    """Sites zeroing the reference's indexed reads make the replay differ."""
    d, _, _ = lifted
    load, _, play, data = sidtrace.psid_parts(sample_psid)
    pcs = survey.executed(sample_psid, FRAMES)
    image = bytes(load) + bytes(data)
    sites = [
        {"pc": p, "addr": [0x200, 0xCFFF], "ok": []}
        for p in sorted(pcs)
        if load <= p < load + len(data)
        and OPCODES[image[p]][1] in ("absx", "absy")
        and p != play
    ]
    assert sites
    got = liftcheck.replay(sample_psid, d / "gen.prg", FRAMES, sites)
    assert got.startswith("MISMATCH")


def test_overrun_effects(lifted, sample_psid, tmp_path):
    """A lift's sites whose rule replaces song data on the original are listed; one that
    replaces no byte of it is none; with no song data every site taking effect is."""
    d, _, _ = lifted
    site = {"pc": 0, "addr": [0x200, 0xCFFF], "ok": [[0x200, 0x200]]}
    pcs = survey.executed(sample_psid, FRAMES)
    load, _, _, data = sidtrace.psid_parts(sample_psid)
    image = bytes(load) + bytes(data)
    sites = [
        {**site, "pc": p}
        for p in sorted(pcs)
        if load <= p < load + len(data) and OPCODES[image[p]][1] in ("absx", "absy")
    ]
    out = tmp_path / "lift"
    out.mkdir()
    (out / "overruns.json").write_text(json.dumps(sites), "utf-8")
    got = liftcheck.overrun_effects(out, sample_psid, FRAMES)
    assert got.split()[1:3] == ["sites", "from"] and int(got.split()[0]) > 0
    (out / "song_data.json").write_text("[[512, 512]]", "utf-8")
    assert liftcheck.overrun_effects(out, sample_psid, FRAMES) == "OK"
    (out / "song_data.json").write_text("[[512, 53247]]", "utf-8")
    assert liftcheck.overrun_effects(out, sample_psid, FRAMES) == got
    assert liftcheck.overrun_effects(d, sample_psid, FRAMES) == "OK"


def test_table():
    """Every measure gets a row, the hand's value beside the lift's."""
    rows = liftcheck.table({"goto": 3, "werror": "clean"}, {"goto": 0}).splitlines()
    assert len(rows) == len(liftcheck.MEASURES) + 1
    gotos = next(r for r in rows if r.startswith("gotos"))
    assert gotos.split()[1:] == ["3", "0"]
    assert next(r for r in rows if r.startswith("unbounded")).split()[1:] == ["-", "-"]


def test_opacity(monkeypatch, tmp_path):
    """Opacity is the census' opaque names plus twice its raw-memory accesses, as
    virtuous-cycles.toml weighs them, its components beside it in the table."""
    assert liftcheck.COMBINE == {
        "opacity": {"opaque-name": 1, "raw-memory": 2},
        "size": {"statements": 1},
    }
    counts = {"goto": 1, "opaque-name": 3, "raw-memory": 4, "lines": 9, "statements": 5}
    monkeypatch.setattr(liftcheck, "census", lambda *_: counts)
    monkeypatch.setattr(liftcheck.transliterate, "compile_prg", lambda *_, **__: None)
    monkeypatch.setattr(liftcheck, "replay", lambda *_: "OK")
    monkeypatch.setattr(
        liftcheck.fcomplex, "score", lambda _: {"total": {"cognitive": 0}}
    )
    got = liftcheck.measure(tmp_path, b"", 1)
    assert got["opacity"] == 11 and got["goto"] == 1 and got["size"] == 5
    row = next(r for r in liftcheck.table(got, {}).splitlines() if "opacity" in r)
    assert row.split()[2:] == [
        "11",
        "=",
        "1*3",
        "opaque-name",
        "+",
        "2*4",
        "raw-memory",
        "-",
    ]


def test_main(sample_psid, tmp_path, capsys):
    """The CLI lifts, measures and prints the table; its JSON holds the lift's measures."""
    psid, out = tmp_path / "t.sid", tmp_path / "t.json"
    psid.write_bytes(sample_psid)
    args = [str(psid), str(tmp_path / "lift"), "--frames", "40", "--json", str(out)]
    assert liftcheck.main(args) == 0
    assert "fcomplex cognitive" in capsys.readouterr().out
    got = json.loads(out.read_text("utf-8"))
    assert got["hand"] == {} and got["lift"]["sidtrace"].startswith("OK 40 frames")


def test_main_crash_leaves_no_json(sample_psid, tmp_path, monkeypatch):
    """A run that fails before measuring removes the previous run's JSON."""
    psid, out = tmp_path / "t.sid", tmp_path / "t.json"
    psid.write_bytes(sample_psid)
    out.write_text('{"lift": {"sidtrace": "OK stale"}}', "utf-8")

    def crash(*_):
        raise RuntimeError("lift failed")

    monkeypatch.setattr(liftcheck, "lift", crash)
    args = [str(psid), str(tmp_path / "lift"), "--frames", "40", "--json", str(out)]
    with pytest.raises(RuntimeError):
        liftcheck.main(args)
    assert not out.exists()


def test_passed_needs_zero_unbounded():
    """A lift passes only with every check OK, -Werror clean, no unmirrored store and no
    unbounded access at all, checked or not; a lifter reporting none fails."""
    good = {"sidtrace": "OK", "orbit": "OK", "effects": "OK", "werror": "clean"}
    good.update(unbounded=0, noset=0, unmirrored=0)
    assert liftcheck.passed(good)
    assert not liftcheck.passed({**good, "unbounded": 1})
    assert not liftcheck.passed({**good, "unbounded": None})
    assert not liftcheck.passed({**good, "unmirrored": 2})
    assert not liftcheck.passed({**good, "orbit": "FAIL 1"})


def test_violations():
    """An access outside its instruction's site hull and tables, or a successor the lift has
    no instruction at, is reported; one inside any of them, or with no bounds, is not.
    """
    sites = [{"pc": 0x1000, "addr": [0x2000, 0x20FF], "ok": [[0x2000, 0x2003]]}]
    tables = [[0x1003, 0x3000, 0x3007, 1, False], [0x1003, 0x3100, 0x3107, 1, False]]
    starts = [0x1000, 0x1003, 0x1006, 0x1008]
    inside = {(0x1000, False): [0x2000, 0x20FF], (0x1003, True): [0x3007, 0x3100]}
    inside[(0x1006, False)] = [0x10, 0xFFFF]
    succ = {0x1006: [0x1008], 0x1008: [0x1000, 0x1003]}
    assert liftcheck.violations(inside, succ, sites, tables, starts) == ([], [])
    outside = {
        (0x1000, False): [0x2100],
        (0x1003, True): [0x3008],
        (0x1006, False): [5],
    }
    got = liftcheck.violations(outside, {0x1006: [0x100A]}, sites, tables, starts)
    assert got == ([0x1000, 0x1003], [0x1006])


def test_extent_bounds():
    """Each table read site's bounds are its object's addresses up to its last overrun entry;
    a store's are none, and no extents give none."""
    extents = {
        "objects": [
            {
                "start": 0x2000,
                "end": 0x2004,
                "entries": [[0x2004, 0x2005, "data"], [0x2006, 0x2006, "variable"]],
                "tables": [{"sites": ["R$1000", "W$1003"]}, {"sites": ["R$1006"]}],
            },
            {"start": 0x3000, "end": 0x3008, "tables": [{"sites": ["R$1009"]}]},
        ]
    }
    assert liftcheck.extent_bounds(extents) == [
        [0x1000, 0x2000, 0x2006],
        [0x1006, 0x2000, 0x2006],
        [0x1009, 0x3000, 0x3007],
    ]
    assert liftcheck.extent_bounds(None) == []


#: ``LDX $10; LDA $2000,X; BEQ +2; INC $10; RTS`` at $1000.
STEPPER = bytes([0xA6, 0x10, 0xBD, 0x00, 0x20, 0xF0, 0x02, 0xE6, 0x10, 0x60])


def _stepper(*extra):
    """RAM with :data:`STEPPER` at $1000, a table of $55 at $2000 and `extra` code after."""
    ram = bytearray(0x10000)
    ram[0x2000:0x2100] = b"\x55" * 0x100
    code = STEPPER[:-1] + bytes(extra) + STEPPER[-1:]
    ram[0x1000 : 0x1000 + len(code)] = code
    return bytes(ram)


def test_walk_closes_and_follows_the_overrun_rule():
    """The orbit runs to its first repeated state, each access and successor logged; a site
    whose object is the table's first four bytes reads zero past them, so the index stops
    there; a load of a volatile address ends the walk."""
    how, frames, acc, succ = liftcheck.walk(
        _stepper(), 0x1000, transliterate.VOLATILE, 1000
    )
    assert (how, frames) == ("closed", 257)
    assert acc[(0x1002, False)] == list(range(0x2000, 0x2100))
    assert acc[(0x1007, True)] == [0x10] and succ[0x1005] == [0x1007]
    site = {"pc": 0x1002, "addr": [0x2000, 0x20FF], "ok": [[0x2000, 0x2003]]}
    how, frames, acc, succ = liftcheck.walk(
        _stepper(), 0x1000, transliterate.VOLATILE, 1000, [site]
    )
    assert (how, frames) == ("closed", 5) and succ[0x1005] == [0x1007, 0x1009]
    how, frames, _, _ = liftcheck.walk(
        _stepper(0xAD, 0x12, 0xD0), 0x1000, transliterate.VOLATILE, 1000
    )
    assert (how, frames) == ("volatile", 1)
    assert liftcheck.walk(_stepper(), 0x1000, (), 3)[:2] == ("open", 4)


def test_orbit_remap_leaves_volatile_and_unredirected_sites():
    """A site with nothing outside its object, or only volatile addresses there, redirects
    nothing."""
    vol = np.zeros(0x10000, bool)
    vol[0xD000:0xE000] = True
    inside = {"pc": 1, "addr": [0x2000, 0x2003], "ok": [[0x2000, 0x2003]]}
    io = {"pc": 2, "addr": [0xD000, 0xD010], "ok": []}
    assert liftcheck.orbit_remap([inside, io], vol) is None
    assert liftcheck.orbit_remap([{**io, "addr": [0xCFFF, 0xD010]}], vol) is not None


def test_check_orbit(lifted, sample_psid, tmp_path):
    """The lift's bounds hold over play's calls; narrowing a table or deleting an executed
    instruction start violates them."""
    d, _, _ = lifted
    bounds = json.loads((d / "bounds.json").read_text("utf-8"))
    if not bounds["tables"]:
        pytest.skip("the lifter reports no table bounds (info['extents'])")
    got = liftcheck.check_orbit(d, sample_psid, 50)
    assert got.startswith("OK ") and "open" in got
    play, states = liftcheck.song_states(sample_psid)
    _, _, acc, succ = liftcheck.walk(states[0], play, transliterate.VOLATILE, 50)
    tab = next(
        t for t in bounds["tables"] if (t[0], False) in acc or (t[0], True) in acc
    )
    bad = tmp_path / "bad"
    shutil.copytree(d, bad)
    narrowed = [[*t[:2], t[1] - 1, *t[3:]] if t == tab else t for t in bounds["tables"]]
    arm = next(p for p, ss in succ.items() if len(ss) > 1)
    starts = [s for s in bounds["starts"] if s != max(succ[arm])]
    (bad / "bounds.json").write_text(json.dumps({"tables": narrowed, "starts": starts}))
    got = liftcheck.check_orbit(bad, sample_psid, 50)
    assert (
        got.startswith("VIOLATED") and f"${tab[0]:04X}" in got and f"${arm:04X}" in got
    )
