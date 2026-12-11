"""tools/layout.py: the layout map of a PSID's play routine."""

import json

import pytest
from deity_informant.smc.asm import assemble
from pysidtracker.header import write_psid

import layout as layout_tool

# A split address table indexed by X feeding the pointer at $FB; parallel arrays $1A00/$1A80.
SPLIT = """
play:
  LDX $30
  INX
  CPX #3
  BNE ok
  LDX #0
ok:
  STX $30
  LDA tlo,X
  STA $FB
  LDA thi,X
  STA $FC
  LDY #0
  LDA ($FB),Y
  STA $1A00,X
  STA $1A80,X
  RTS
tlo: .byte lo(d0),lo(d1),lo(d2)
thi: .byte hi(d0),hi(d1),hi(d2)
d0: .byte 1
d1: .byte 2
d2: .byte 3
"""


def _psid(code, play, load=0x1000, init=0x1000):
    return write_psid(load=load, init=init, play=play, image=code, flags=0x14)


def test_tool(tmp_path, capsys):
    """The layout map of a PSID's play: its tune, summary, starts, accesses and table text."""
    img, lab = assemble("init:\n  RTS\n" + SPLIT)
    code = bytes(img[0x1000 : lab["d2"] + 1])
    path = tmp_path / "t.sid"
    path.write_bytes(_psid(code, lab["play"]))
    out = tmp_path / "m.json"
    assert layout_tool.main([str(path), "--calls", "20", "--json", str(out)]) == 0
    m = json.loads(out.read_text())
    assert m["tune"] == {
        "init": 0x1000,
        "play": lab["play"],
        "songs": 1,
        "song": 1,
        "calls": 20,
    }
    assert layout_tool.summary(m) == {
        "address_table": 1,
        "array": 4,
        "parallel_array": 1,
        "pointer": 1,
        "conflicts": 0,
    }
    assert set(m["starts"]) >= {lab["play"], lab["ok"]} and lab["d0"] not in m["starts"]
    assert [lab["tlo"], lab["d2"]] in m["accessed"] and [0x30, 0x30] in m["accessed"]
    text = capsys.readouterr().out
    assert f"address_table  ${lab['tlo']:04X}-${lab['thi'] + 2:04X}" in text
    with pytest.raises(ValueError):
        layout_tool.song_layout(_psid(code, 0))
