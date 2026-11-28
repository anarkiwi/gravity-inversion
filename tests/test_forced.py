"""Tests for tools/forced.py on a synthetic PSID whose play has branches a song takes one way:
into code, into code with a branch of its own, and into the song table.
"""

import json

import numpy as np
import pytest
from jennings.acme import assemble

import forced
import fuzzplayer
import liftcheck
import transliterate

PLAYER = """
init:
    rts
play:
    ldy pos
    lda song,y
bsong bmi special
back:
    sta $d400
    lda mode
bmode bne song
    iny
    tya
    and #3
    sta pos
    rts
special:
    lda deep
bdeep beq +
    inc extra
+   lda #0
    jmp back
song !byte $60, $18, $38, $60
pos !byte 0
mode !byte 0
deep !byte 0
extra !byte 0
"""


@pytest.fixture(scope="module", name="tune")
def fixture_tune():
    """(PSID, symbols) of the synthetic player."""
    return assemble(fuzzplayer.HEADER + PLAYER + "\n}\n")


@pytest.fixture(scope="module", name="base")
def fixture_base(tune):
    """(image, play, proven) of the synthetic PSID's post-init state."""
    play, (image,) = liftcheck.song_states(tune[0])
    return image, play, forced.proven(image, play, transliterate.VOLATILE)


def test_one_way_branches(tune, base):
    """The certificate has the two branches of play's own path one-way, each with the
    successor it takes; the table is song data and no instruction is."""
    _, syms = tune
    image, _, (edges, first, data) = base
    mem = np.frombuffer(image, np.uint8)
    one = forced.gaps(edges, mem)
    assert one == {syms["bsong"]: syms["bsong"] + 2, syms["bmode"]: syms["bmode"] + 2}
    assert forced.other_side(mem, syms["bsong"], one[syms["bsong"]]) == syms["special"]
    assert forced.other_side(mem, syms["bsong"], syms["special"]) == syms["bsong"] + 2
    assert data[syms["song"] : syms["song"] + 4].all() and not data[syms["play"]]
    assert first[syms["play"]] == 0 and syms["special"] not in first


def test_forced_run(tune, base):
    """A forced branch runs its other side to the return; one never reached gives None; one
    that runs the song table, or leaves the code given, is refused."""
    _, syms = tune
    image, play, (_, _, data) = base
    shot, code = forced.snapshots(image, play, [0])[0], ~data
    got = forced.run(shot, play, ((syms["bsong"], syms["special"]),), code)
    taken, inner = (
        syms["bsong"] << 16 | syms["special"],
        syms["bdeep"] << 16 | syms["bdeep"] + 2,
    )
    assert taken in got.tolist() and inner not in got.tolist()
    assert forced.run(shot, play, ((0xFFFF, 0),), code) is None
    assert forced.run(shot, play, ((syms["bmode"], syms["song"]),), code) is False
    assert forced.run(shot, play, ((syms["bsong"], syms["special"]),), ~code) is False
    deep = ((syms["bsong"], syms["special"]), (syms["bdeep"], syms["bdeep"] + 2))
    assert inner in forced.run(shot, play, deep, code)
    assert forced.run(shot, play, (deep[0], (syms["bmode"] + 99, 0)), code) is None


def test_report(tune):
    """Forcing leaves only the branch into the song table one-way, reported as a stray; the
    branch found in forced code is forced too, and no forced edge is one the song takes.
    """
    psid, syms = tune
    got = forced.report(psid)
    assert got["one_way"] == [2, 1] and got["left"] == [syms["bmode"]]
    assert got["strays"] == [[syms["bmode"], syms["song"]]]
    assert got["instructions"][1] > got["instructions"][0] and got["runs"] == 2
    edges = {tuple(e) for e in got["forced_edges"]}
    assert {
        (syms["bdeep"], syms["bdeep"] + 2),
        (syms["bdeep"], syms["bdeep"] + 5),
    } <= edges
    assert (syms["bsong"], syms["bsong"] + 2) not in edges
    assert [t["calls"] for t in got["certify"]] == [4] and got["certify"][0][
        "seconds"
    ] >= 0


def test_gaps_sides():
    """A branch is one-way where it only falls through or only branches, to however many
    targets a stored operand gives it; one that does both is not."""
    mem = np.zeros(0x10000, np.uint8)
    mem[[0x10, 0x20, 0x30]] = 0x90
    keys = np.asarray(
        [0x10 << 16 | 0x40, 0x10 << 16 | 0x50, 0x20 << 16 | 0x22, 0x30 << 16 | 0x32]
        + [0x30 << 16 | 0x60],
        np.int64,
    )
    assert forced.gaps(keys, mem) == {0x10: 0x40, 0x20: 0x22}
    assert forced.other_side(mem, 0x10, 0x50) == 0x12


def test_cli(tune, tmp_path, capsys):
    """The command line prints each tune's counts and writes the same report as JSON."""
    path, out = tmp_path / "synthetic.sid", tmp_path / "f.json"
    path.write_bytes(tune[0])
    assert forced.main([str(path), "--json", str(out)]) == 0
    got = json.loads(out.read_text("utf-8"))[str(path)]
    assert got["one_way"] == [2, 1]
    text = capsys.readouterr().out
    assert "synthetic: instructions" in text and f"left ${tune[1]['bmode']:04X}" in text


def test_overlapping_starts():
    """A start inside another instruction breaks the rule, the new one inside a known one or
    a known one inside a new one; known overlaps stand, and an instruction whose opcode
    play stores has no fixed extent."""
    mem = bytearray(0x10000)
    mem[0x1000:0x1006] = bytes([0xAD, 0x00, 0x20, 0xA9, 0x60, 0x60])
    known = np.zeros(0x10000, bool)
    known[[0x1000, 0x1003]] = True
    code = forced.Code(np.ones(0x10000, bool), known)
    assert code.fault(mem, [0x1000, 0x1003, 0x1005]) is None
    assert code.fault(mem, [0x1004]) == "starts $1004 inside another instruction"
    assert code.fault(mem, [0x1002]) == "starts $1002 inside another instruction"
    mem[0x0FFF] = 0x2C
    assert code.fault(mem, [0x0FFF]) == "starts $1000 inside another instruction"
    both = known.copy()
    both[0x1004] = True
    assert forced.Code(np.ones(0x10000, bool), both).fault(mem, [0x1004]) is None
    stored = np.zeros(0x10000, bool)
    stored[0x1003] = True
    assert forced.Code(code.allowed, known, stored).fault(mem, [0x1004]) is None
    outside = forced.Code(np.zeros(0x10000, bool))
    assert outside.fault(mem, [0x1003]) == "runs $1003, outside the code"


def test_inputs():
    """I/O reads are answered per register, mirrors alike: scripted reads by their count,
    the others the image's byte at the register."""
    image = bytearray(0x10000)
    image[0xD41B], image[0xD41C], image[0xDC04] = 7, 9, 3
    feed = forced.Inputs({(0xD41B, 1): 0x80, (0xDC04, 0): 0x55}, image=bytes(image))
    got = [feed.read(a) for a in (0xD41B, 0xD43B, 0xD7FC, 0xD41B, 0xDCF4, 0xDC04)]
    assert got == [7, 0x80, 9, 7, 0x55, 3]
    assert feed.at().read(0xD41B) == 7
    assert feed.counts == {0xD41B: 3, 0xD41C: 1, 0xDC04: 2}
    assert 0xD41B in forced.INPUTS and 0xD7FC in forced.INPUTS
    assert 0xD000 in forced.INPUTS and len(forced.INPUTS) == 0x1000
    regs = [0xD020, 0xD060, 0xD3D2, 0xD800, 0xDD1D, 0xDE01]
    assert [forced.register(a) for a in regs] == [
        0xD020,
        0xD020,
        0xD012,
        0xD800,
        0xDD0D,
        0xDE01,
    ]


def _hardware(name):
    """(PSID, symbols, image, play) of :data:`fuzzplayer.HARDWARE` player `name`."""
    psid, syms = assemble(fuzzplayer.hardware(name))
    play, (image,) = liftcheck.song_states(psid)
    return psid, syms, image, play


def _independent(name, address):
    """Assert :data:`fuzzplayer.HARDWARE` player `name`, reading `address` at play, is
    certified input-independent, its site listed, with no song data in I/O."""
    psid, syms, image, play = _hardware(name)
    facts = []
    _, _, data = forced.proven(image, play, transliterate.VOLATILE, timing=facts)
    site = [[syms["play"], address]]
    assert facts[0]["reads"] == site and not data[0xD000:0xE000].any()
    want = {"hardware": "independent", "reads": site}
    assert forced.hardware(facts) == want
    r = forced.report(psid)
    assert {k: r[k] for k in want} == want and "uncertified" not in r
    words = f"input-independent, reads ${syms['play']:04X}:${address:04X}"
    assert forced.says_hardware(r) == words


@pytest.mark.parametrize(
    "name,address",
    [("timer_reset", 0xDC04), ("border_reset", 0xD020), ("volume", 0xD418)],
)
def test_independent(name, address):
    """A hardware read whose value reaches only hardware writes, a copy to the SID or a
    read-modify-write of the border colour or the volume, is certified input-independent.
    """
    _independent(name, address)


@pytest.mark.xfail(
    strict=True,
    raises=forced.Dependent,
    reason="jennings 0.27.2 holds the flags at play's return as state",
)
@pytest.mark.parametrize("name,address", [("timer", 0xDC04), ("border", 0xD020)])
def test_independent_flags(name, address):
    """The same reads leaving their flags at play's return, which no call reads before
    setting, are input-independent."""
    _independent(name, address)


@pytest.mark.parametrize(
    "name,address,steers",
    [
        ("branch", 0xDC04, "branch"),
        ("index", 0xD012, "access"),
        ("state", 0xDC04, "state cell"),
    ],
)
def test_dependent(name, address, steers):
    """A hardware read steering a branch, a table index or a state cell a later call
    branches on is refused, each site named with what it steers in jennings' words."""
    psid, _, image, play = _hardware(name)
    with pytest.raises(forced.Dependent) as e:
        forced.proven(image, play, transliterate.VOLATILE)
    (site,) = e.value.json()
    assert (site["address"], site["register"], site["steers"]) == (
        address,
        address,
        steers,
    )
    assert site["detail"] in str(e.value) and "depends on input" in str(e.value)
    r = forced.report(psid)
    assert r["hardware"] == "dependent" and r["dependent"] == [site]
    assert r["uncertified"] == str(e.value) and "instructions" not in r
    assert forced.says_hardware(r).startswith("input-dependent: ")
    assert not forced.hardware(error=forced.Uncertified("x"))


def test_no_hardware(tune, capsys, tmp_path):
    """A play loading no I/O is certified with no hardware load, and says so."""
    r = forced.report(tune[0])
    assert r["hardware"] == "none" and r["reads"] == []
    path = tmp_path / "plain.sid"
    path.write_bytes(tune[0])
    assert forced.main([str(path)]) == 0
    assert "plain: certified, no hardware load" in capsys.readouterr().out
