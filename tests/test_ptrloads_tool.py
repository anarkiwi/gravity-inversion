"""tools/ptrloads.py: the pointer loads of a PSID's lift and what bounds each."""

# pylint: disable=protected-access

import json
import struct

from deity_informant.smc.asm import assemble

import ptrloads

#: Pair ``$FB`` set by init to one of four runs by ``A``, read by play from its start until a
#: sign-bit marker.
SIGN = """
init:   AND #$03
        TAX
        LDA tlo,X
        STA $FB
        LDA thi,X
        STA $FC
        RTS
tlo:    .byte lo(r0), lo(r1), lo(r2), lo(r3)
thi:    .byte hi(r0), hi(r1), hi(r2), hi(r3)
r0:     .byte 1, 2, 3, 4, 5, 128, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17
r1:     .byte 4, 5, 6, 7, 8, 9, 10, 11, 12, 128, 17, 17, 17, 17, 17, 17
r2:     .byte 7, 8, 9, 128, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17
r3:     .byte 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 128, 17, 17, 17
play:   NOP
        LDY #0
loop:   LDA ($FB),Y
        BMI done
        STA $C001
        INY
        BNE loop
done:   RTS
end:
"""

#: Three objects, each with a record selector, a cursor into the record its pointer names and
#: an offset into one array of segments, kept between calls of play.
CURSOR = """
init:   AND #$03
        LDX #2
iloop:  STA sel,X
        TAY
        LDA start,Y
        STA pos,X
        LDA #0
        STA cur,X
        LDA #1
        STA cnt,X
        TYA
        CLC
        ADC #1
        AND #$03
        DEX
        BPL iloop
        RTS
play:   LDX #2
vloop:
        LDY pos,X
seg:    LDA flat,Y
        BPL keep
        LDY sel,X
        LDA start,Y
        STA pos,X
        JMP rec
keep:   STA $C002
        INC pos,X
rec:    LDY sel,X
        LDA tlo,Y
        STA $FB
        LDA thi,Y
        STA $FC
        LDY cur,X
rd:     LDA ($FB),Y
        BMI next
        STA $C001
        INC cur,X
        JMP done
next:   LDA #0
        STA cur,X
        LDY sel,X
        LDA nxt,Y
        STA sel,X
done:   DEX
        BPL vloop
        RTS
tlo:    .byte lo(r0), lo(r1), lo(r2), lo(r3)
thi:    .byte hi(r0), hi(r1), hi(r2), hi(r3)
nxt:    .byte 2, 0, 3, 1
start:  .byte 0, 3, 9, 18
r0:     .byte 1, 2, 3, 128
r1:     .byte 6, 7, 8, 9, 10, 128
r2:     .byte 11, 12, 13, 14, 15, 16, 17, 128
r3:     .byte 16, 17, 18, 19, 20, 21, 22, 23, 24, 128
flat:   .byte 1, 2, 128, 8, 9, 10, 11, 12, 128, 15, 16, 17, 18, 19, 20, 21, 22, 128, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 128
sel:    .byte 0, 0, 0
cur:    .byte 0, 0, 0
pos:    .byte 0, 0, 0
cnt:    .byte 0, 0, 0
end:
"""


def psid(src):
    """``(PSID bytes, labels)`` of ``src`` at ``$1000`` with entries ``init`` and ``play``,
    four songs."""
    img, labels = assemble(src)
    body = bytes(img[0x1000 : labels["end"]])
    hdr = b"PSID" + struct.pack(
        ">HHHHHHHI", 2, 0x7C, 0x1000, labels["init"], labels["play"], 4, 1, 0
    )
    return hdr + b"\0" * 0x60 + struct.pack(">HBBBB", 0, 0, 0, 0, 0) + body, labels


def test_rows_name_each_pointer_load(tmp_path, capsys):
    """The walk's load is listed with its pair, ``Y`` and a proven hull holding the runs
    (the song's pointer is song data: the hull is the data block's); ``--json`` writes the
    rows."""
    data, labels = psid(SIGN)
    rows = ptrloads.survey(data)
    [row] = [r for r in rows if r["pc"] == labels["loop"]]
    assert row["mode"] == "(zp),Y" and row["zp"] == 0xFB and row["y"] == "0-255"
    assert row["proven"][0] <= labels["r0"] and labels["r3"] < row["proven"][1]
    f = tmp_path / "t.sid"
    f.write_bytes(data)
    out = tmp_path / "rows.json"
    assert ptrloads.main([str(f), "--json", str(out)]) == 0
    assert f"${labels['loop']:04X} (zp),Y $FB" in capsys.readouterr().out
    assert json.loads(out.read_text())[str(f)][0]["pc"] == rows[0]["pc"]
    assert ptrloads._span(b"") == "-" and ptrloads._hex(None) == "-"


def test_every_access_has_the_memory_maps_verdict(tmp_path, capsys):
    """``--all``: the cursors' loads, their bases in the program, read plain; the verdicts
    name why an access is held to the program or not."""
    data, labels = psid(CURSOR)
    rows = {r["pc"]: r for r in ptrloads.survey(data, every=True)}
    assert all(rows[labels[n]]["verdict"].startswith("plain") for n in ("rd", "seg"))
    assert ptrloads.verdict(
        (0x1000, 0x1000), (0x1000, 0x1001), True, (0x1000, 0x1010)
    ) == ("plain, checked by the memory map")
    held = (0x1000, labels["end"])
    assert ptrloads.verdict(None, None, False, held) == "no base"
    assert ptrloads.verdict((0, 0xFFFF), None, False, held) == "base unknown"
    assert ptrloads.verdict((0xD400, 0xD400), None, False, held) == "base in I/O"
    assert (
        ptrloads.verdict((0x4000, 0x4000), None, False, held)
        == "base outside the program"
    )
    assert ptrloads.verdict((0x1000, 0x1000), None, False, held).startswith(
        "entry words"
    )
    assert ptrloads.verdict((0x1000, 0x1000), (0x1000, 0x1001), False, held) == "plain"
    f = tmp_path / "t.sid"
    f.write_bytes(data)
    assert ptrloads.main([str(f), "--all"]) == 0
    assert f"${labels['rd']:04X} LDA indy" in capsys.readouterr().out
