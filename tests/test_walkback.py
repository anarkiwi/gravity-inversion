"""Tests for tools/walkback.py on synthetic PSIDs whose guards are each read back to a song byte,
a constant the player stores, or a patch that would run the song table.
"""

import json

import numpy as np
import pytest
from jennings.acme import assemble

import forced
import fuzzplayer
import liftcheck
import walkback as W

COUNT = """
    inx
    cpx #4
    bne +
    ldx #0
+   stx pos
    rts
"""

IMMEDIATE = f"""
init:
    rts
play:
    ldx pos
    lda song,x
    cmp #$42
guard beq hit
back:
{COUNT}
hit:
    inc extra
    jmp back
song !byte 1, 2, 3, 4
pos !byte 0
extra !byte 0
"""

MODE = f"""
init:
    rts
play:
    jmp (vec)
normal:
    ldx pos
    lda song,x
    cmp #$80
guard bcc +
    lda #<modal
    sta vec
    lda #>modal
    sta vec+1
+
{COUNT}
modal:
    inc extra
    rts
vec !word normal
song !byte 1, 2, 3, 4
pos !byte 0
extra !byte 0
"""

OFFSET = f"""
init:
    rts
offsets !byte 0, t1 - t0, t2 - t0
play:
    ldx pos
    ldy song,x
    lda offsets,y
    sta guard+1
    clc
guard bcc t0
t0  inc c0
    jmp back
t1  inc c1
    jmp back
t2  inc c2
    jmp back
back:
{COUNT}
song !byte 0, 0, 0, 0
pos !byte 0
c0 !byte 0
c1 !byte 0
c2 !byte 0
"""

CONSTANT = """
init:
    rts
play:
set lda #5
    sta cell
    lda cell
    cmp #5
guard bne +
    inc extra
+   rts
cell !byte 0
extra !byte 0
"""

TABLE = f"""
init:
    rts
play:
    ldx pos
    lda song,x
    cmp #$60
guard beq song
{COUNT}
song !byte 1, 2, 3, 4
pos !byte 0
"""

PUSHED = f"""
init:
    rts
play:
    ldx pos
    ldy song,x
    lda hi,y
    pha
    lda lo,y
    pha
guard rts
t0  inc c0
    jmp back
t1  inc c1
    jmp back
back:
{COUNT}
lo !byte <(t0 - 1), <(t1 - 1)
hi !byte >(t0 - 1), >(t1 - 1)
song !byte 0, 0, 0, 0
pos !byte 0
c0 !byte 0
c1 !byte 0
"""

TWO = f"""
init:
    rts
play:
    ldx pos
    lda song,x
    sta ptr
    lda song+4,x
    sta ptr+1
guard jmp (ptr)
t0  inc c0
    jmp back
back:
{COUNT}
song !byte <t0, <t0, <t0, <t0, >t0, >t0, >t0, >t0
ptr !word 0
pos !byte 0
c0 !byte 0
"""

SELECTORS = f"""
init:
    rts
play:
    ldx pos
    ldy song,x
    lda lo,y
    sta ptr
    ldy song+4,x
    lda hi,y
    sta ptr+1
guard jmp (ptr)
t0  inc c0
    jmp back
back:
{COUNT}
lo !byte <t0
hi !byte >t0
song !byte 0, 0, 0, 0, 0, 0, 0, 0
ptr !word 0
pos !byte 0
c0 !byte 0
"""

JUMPS = f"""
init:
    rts
jumps !byte <t0, <t1, <t2
play:
    ldx pos
    lda song,x
    bmi +
    lda #0
+   and #3
    tay
    lda jumps,y
    sta guard+1
guard jsr t0
{COUNT}
t0  lda #$60
    sta c0
    rts
t1  lda #$60
    sta c1
    rts
t2  lda #$60
    sta c2
    rts
song !byte 1, 2, 3, 4
pos !byte 0
c0 !byte 0
c1 !byte 0
c2 !byte 0
"""

NIBBLE = f"""
init:
    rts
offsets !byte 0, 0, t2 - t0, t3 - t0, t4 - t0
play:
    ldx pos
    lda song,x
    cmp #$20
    bcc back
    lsr
    lsr
    lsr
    lsr
    tay
    lda offsets,y
    sta guard+1
clear clc
guard bcc t0
t0  rts
t2  inc c2
    jmp back
t3  inc c3
    jmp back
t4  inc c4
back:
{COUNT}
song !byte $21, $32, $23, $34
pos !byte 0
c2 !byte 0
c3 !byte 0
c4 !byte 0
"""

VOICE3 = {
    "write": f"""
init:
    rts
play:
    lda $d41b
    sta $d400
    ldx pos
    lda song,x
    cmp #$42
guard beq hit
back:
{COUNT}
hit:
    inc extra
    jmp back
song !byte 1, 2, 3, 4
pos !byte 0
extra !byte 0
""",
    "branch": """
init:
    rts
play:
    lda $d43b
    cmp #$80
guard bcs hit
    rts
hit inc extra
    rts
extra !byte 0
""",
    "index": """
init:
    rts
play:
    ldx $d41c
    lda lo,x
    sta guard+1
guard jmp t0
t0  inc c0
    rts
t1  inc c1
    rts
lo !byte <t0, <t1
c0 !byte 0
c1 !byte 0
""",
    "other": f"""
init:
    rts
play:
    lda $d41b
    ldx pos
    lda song,x
    cmp #$42
guard beq hit
back:
{COUNT}
hit:
    lda $d012
    sta extra
    jmp back
song !byte 1, 2, 3, 4
pos !byte 0
extra !byte 0
""",
}


def _tune(src):
    """(PSID, symbols) of a synthetic player."""
    return assemble(fuzzplayer.HEADER + src + "\n}\n")


@pytest.fixture(scope="module", name="reports")
def fixture_reports():
    """{name: (report, symbols)} of each synthetic player."""
    out = {}
    for name, src in {
        "immediate": IMMEDIATE,
        "mode": MODE,
        "offset": OFFSET,
        "constant": CONSTANT,
        "table": TABLE,
        "pushed": PUSHED,
        "two": TWO,
        "selectors": SELECTORS,
        "jumps": JUMPS,
        "nibble": NIBBLE,
        **{f"voice3-{k}": v for k, v in VOICE3.items()},
    }.items():
        psid, syms = _tune(src)
        out[name] = (W.report(psid), syms, psid)
    return out


def _guard(report, pc, name=None):
    """The unresolved entry of guard `pc` of `report`, or of the symbol `name` of `pc`'s
    symbols where given."""
    at = pc if name is None else pc[name]
    return next(u for u in report["unresolved"] if u["guard"] == at)


def test_immediate(reports):
    """A song byte compared with an immediate is patched to that immediate, the first one the
    guard's call loads, and the branch's other side runs."""
    r, syms, _ = reports["immediate"]
    assert [p["changes"] for p in r["patches"]] == [[[syms["song"], 1, 0x42]]]
    assert r["patches"][0]["guard"] == syms["guard"]
    assert [syms["guard"], syms["hit"]] in r["patched_edges"]
    assert syms["hit"] in r["executed"] and not r["unresolved"]


def test_mode_in_later_call(reports):
    """A command byte sets a mode in one call whose code runs in the next: forcing stores the
    mode but never runs its code, the patched run (the byte at the compared immediate) does.
    """
    r, syms, psid = reports["mode"]
    edges = {tuple(e) for e in forced.report(psid)["forced_edges"]}
    assert not any(syms["modal"] in e for e in edges)
    assert [p["changes"] for p in r["patches"]][0] == [[syms["song"], 1, 0x80]]
    assert syms["modal"] in r["executed"]
    assert r["instructions"]["patched"] > r["instructions"]["forced"]


def test_offset_table(reports):
    """A branch offset the player rewrites from a table indexed by a song byte reaches each
    target: the byte set to each other index of the table, none past it (code)."""
    r, syms, _ = reports["offset"]
    got = sorted(
        p["changes"][0][2] for p in r["patches"] if p["guard"] == syms["guard"]
    )
    assert got == [1, 2]
    assert all(p["changes"][0][0] == syms["song"] for p in r["patches"])
    assert {syms["t1"], syms["t2"]} <= set(r["executed"])


def test_constant(reports):
    """A branch on a constant the player stores stops at the instruction setting it."""
    r, syms, _ = reports["constant"]
    u = _guard(r, syms["guard"])
    assert u["reason"] == W.CONSTANT and u["pc"] == syms["set"] and not r["patches"]
    assert r["reasons"] == {W.CONSTANT: 1}


def test_song_table(reports):
    """The patch that sends a branch into the song table is rejected with its rule."""
    r, syms, _ = reports["table"]
    u = _guard(r, syms, "guard")
    assert u["reason"] == W.REJECTED and f"${syms['song']:04X}" in u["detail"]
    assert not r["patches"]


def test_pushed_return(reports):
    """A return to an address pushed from tables indexed by a song byte reaches the other
    entry, the byte set to its index."""
    r, syms, _ = reports["pushed"]
    assert [p["changes"] for p in r["patches"]] == [[[syms["song"], 0, 1]]]
    assert syms["t1"] in r["executed"]


def test_pointer_table(reports):
    """A jump through a pointer loaded from a table is walked to the table's index, not the
    table: the pointer's loads are transfer targets and no patch writes the table."""
    r, syms, _ = reports["two"]
    u = _guard(r, syms["guard"])
    assert u["reason"] == W.NO_DATA and u["kind"] == "indirect"
    assert u["loc"] == f"${syms['pos']:04X}" and not r["patches"]
    assert r["targets"] == [syms["play"] + 3, syms["play"] + 9]


def test_two_bytes(reports):
    """A jump through a pointer whose bytes two song bytes select needs both at once."""
    r, syms, _ = reports["selectors"]
    u = _guard(r, syms["guard"])
    assert u["reason"] == W.TWO_BYTES and u["kind"] == "indirect"
    assert f"${syms['song']:04X}" in u["detail"]


def test_jump_table_in_code(reports):
    """A jump table among play's code is never patched: each target is reached through the
    command byte selecting it, and no run starts inside an instruction."""
    r, syms, _ = reports["jumps"]
    written = {a for p in r["patches"] for a, _, _ in p["changes"]}
    assert written == {syms["song"]}
    assert {syms["t0"], syms["t1"], syms["t2"]} <= set(r["executed"])
    inner = {syms[t] + k for t in ("t0", "t1", "t2") for k in (1, 3)}
    assert not inner & set(r["executed"])
    assert r["targets"] == [syms["play"] + 13]


def test_nibble_dispatch(reports):
    """A branch used as a jump, its operand stored from a table indexed by a song byte's high
    nibble: the entry the song never selects is reached by patching the byte; the entry no
    byte that reaches the guard selects is the side forcing runs, the flag a constant.
    """
    r, syms, psid = reports["nibble"]
    got = {p["changes"][0][2] >> 4 for p in r["patches"] if p["guard"] == syms["guard"]}
    assert got == {4} and syms["t4"] in r["executed"]
    assert [syms["guard"], syms["t0"]] in forced.report(psid)["forced_edges"]
    assert (
        syms["t0"] in r["executed"]
        and r["instructions"]["forced"] > r["instructions"]["certificates"]
    )
    u = _guard(r, syms["guard"])
    assert u["reason"] == W.CONSTANT and u["pc"] == syms["clear"]


def test_explain(reports, tmp_path, capsys):
    """The command line prints one guard's walk: its roots, the song byte with each hop,
    and where each value of the byte sends the guard."""
    psid, syms = reports["nibble"][2], reports["nibble"][1]
    path = tmp_path / "nibble.sid"
    path.write_bytes(psid)
    assert W.main([str(path), "--hops", hex(syms["guard"])]) == 0
    text = capsys.readouterr().out
    assert f" root C: stop Stop(call=0, pc={syms['clear']}" in text
    assert f"  source ${syms['song']:04X} = $21" in text
    assert f"00:${syms['t0']:04X} 20:${syms['t2']:04X} 30:${syms['t3']:04X}" in text
    assert f"40:${syms['t4']:04X} 50:" in text and "!" in text


def test_jump_table_overlap():
    """The jump table patched to a byte inside a target's first instruction is a run that
    starts there, which the shared rule rejects; the table as it stands is kept."""
    psid, syms = _tune(JUMPS)
    play, (image,) = liftcheck.song_states(psid)
    known = forced.starts(W.observe(image, play, 4, forced.Code(_span(image)))[0])
    rule = forced.Code(_span(image), known)
    bad = bytearray(image)
    bad[syms["jumps"]] = (syms["t0"] + 1) & 0xFF
    got = W.observe(bytes(bad), play, 4, rule)
    assert got == f"starts ${syms['t0'] + 1:04X} inside another instruction"
    assert not isinstance(W.observe(image, play, 4, rule), str)


def _span(image):
    """bool [65536]: the whole address space, as a :class:`forced.Code` allows it."""
    return np.ones(len(image), bool)


def test_voice3_written(reports):
    """A tune copying voice 3 to the SID is certified input-independent, its read site
    listed; its guard is walked, and the patched run, which reads voice 3 with no script, is
    kept."""
    r, syms, psid = reports["voice3-write"]
    assert "uncertified" not in r and r["hardware"] == "independent"
    assert r["reads"] == forced.report(psid)["reads"] == [[syms["play"], 0xD41B]]
    (kept,) = r["patches"]
    assert (kept["changes"], kept["inputs"]) == ([[syms["song"], 1, 0x42]], [])
    assert syms["hit"] in r["executed"]


def test_voice3_compared(reports):
    """A branch on a compare of a voice 3 read (a mirror) is sent the other way by a script
    of that read: the first read of the register returns the compared immediate."""
    r, syms, _ = reports["voice3-branch"]
    assert r["hardware"] == "dependent" and "depends on input" in r["uncertified"]
    assert [p["inputs"] for p in r["patches"]] == [[[0xD41B, 0, 0, 0x80]]]
    assert [p["changes"] for p in r["patches"]] == [[]]
    assert syms["hit"] in r["executed"] and not r["unresolved"]


def test_voice3_index(reports):
    """A voice 3 read indexing a jump table is scripted to the other entry's index."""
    r, syms, _ = reports["voice3-index"]
    assert r["hardware"] == "dependent"
    assert [p["inputs"] for p in r["patches"]] == [[[0xD41C, 0, 0, 1]]]
    assert syms["t1"] in r["executed"] and r["targets"] == [syms["play"] + 3]


def test_plain_run(tmp_path, capsys):
    """A tune dependent on voice 3 whose plain run loads other I/O is walked from that plain
    run, every I/O read an input: the report and the command line say why it has no
    certificate."""
    psid, syms = _tune(VOICE3["branch"].replace("rts\nhit", "lda $d012\n    rts\nhit"))
    got = W.report(psid)
    assert got["hardware"] == "dependent" and got["patches"]
    path = tmp_path / "plain.sid"
    path.write_bytes(psid)
    assert W.main([str(path), "--jobs", "1"]) == 0
    text = capsys.readouterr().out
    assert (
        f"plain: no certificate: play at ${syms['play']:04X} depends on input" in text
    )
    assert "plain: instructions" in text


def test_other_io_input(reports):
    """A patched run loading I/O other than voice 3 is kept, the read an input, and runs
    the guard's other side; its tune, whose voice 3 read is overwritten, is certified.
    """
    r, syms, _ = reports["voice3-other"]
    assert r["hardware"] == "independent" and syms["hit"] in r["executed"]
    assert syms["guard"] not in [u["guard"] for u in r["unresolved"]]


def test_evaluate_reads_off_instructions():
    """The P-Code evaluator gives a compare's carry, an add's carry and an indexed load's
    value for every value of the varied input, as the 6502 defines them."""
    v = np.arange(256, dtype=np.int64)
    mem = np.zeros(0x10000, np.uint8)
    mem[0x2000:0x2100] = np.arange(256)[::-1]
    span = np.ones(0x10000, bool)
    span[0x2080] = False

    def trace(code, regs, loads=(), vals=(), smc=()):
        rec = (0x1000, bytes(code + [0] * (3 - len(code))), loads, vals, (), 0xFF, smc)
        return W.Trace([rec], [regs], mem)

    regs = (0, 0, 0, 0xFF, 0)
    get, ok = W.evaluate(trace([0xC9, 0x30], regs), 0, "A", v, span)
    assert (get("C") == (v >= 0x30)).all() and (get("Z") == (v == 0x30)).all()
    assert ok.all()
    get, _ = W.evaluate(trace([0x69, 0xF0], (0, 0, 0, 0xFF, 1)), 0, "A", v, span)
    assert (get("A") == (v + 0xF1) & 0xFF).all() and (
        get("C") == (v + 0xF1 > 255)
    ).all()
    get, ok = W.evaluate(
        trace([0xBD, 0, 0x20], regs, (0x2000,), (255,)), 0, "X", v, span
    )
    assert (get("A") == 255 - v).all() and (ok == (v < 0x80)).all()
    get, _ = W.evaluate(trace([0xA9, 7], regs, smc=(1,)), 0, 0x1001, v, span)
    assert (get("A") == v).all()
    indirect = trace([0xB1, 0x10], regs, (0x10, 0x11, 0), (0, 0, 0), (1,))
    with pytest.raises(W.Unsupported):
        W.evaluate(indirect, 0, 0x1001, v, span)


def test_cli(reports, tmp_path, capsys):
    """The command line prints each tune's counts and unresolved guards, writes the report as
    JSON and the kept patched images."""
    psid = reports["immediate"][2]
    path, out = tmp_path / "synthetic.sid", tmp_path / "w.json"
    path.write_bytes(psid)
    args = [
        str(path),
        "--json",
        str(out),
        "--images",
        str(tmp_path / "img"),
        "--jobs",
        "2",
    ]
    assert W.main(args) == 0
    got = json.loads(out.read_text("utf-8"))[str(path)]
    assert got["patches"] == reports["immediate"][0]["patches"]
    images = np.load(tmp_path / "img" / "synthetic.npz")["images"]
    assert images.shape == (1, 0x10000)
    assert images[0][reports["immediate"][1]["song"]] == 0x42
    assert "synthetic: instructions" in capsys.readouterr().out
