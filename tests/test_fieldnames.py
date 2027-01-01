"""Test external table names on overlapping certified accesses."""

import pytest
from jennings import dasm
from pypsid import write_psid

from sidlifter import (
    emission,
    playerlayout,
    runscope,
    transliterate,
)


@pytest.mark.parametrize("length", [2, 4])
def test_proven_view(monkeypatch, length):
    """A view covers every witnessed access while sharing the enclosing array."""
    program = dasm.assemble(
        """
        init: RTS
        play: LDX #3
        repeat: LDA field,X
        EOR voices,X
        STA $D400
        DEX
        BPL repeat
        RTS
        field: .byte 1,2
        voices: .byte 3,4,5,6
        """,
        origin=0x1000,
    )
    psid = write_psid(
        load=program.origin,
        init=program.labels["init"],
        play=program.labels["play"],
        image=bytes(program.code),
    )
    start = program.labels["voices"]
    monkeypatch.setattr(
        playerlayout, "layout", lambda _: [playerlayout.Table(start, length, "voices")]
    )
    code, _, info = transliterate.transliterate(
        psid, "gen.h", synthetic=False, scope=runscope.Asked(calls=3)
    )
    assert list(info["memory"].values()) == [(start - 2, start + 3)]
    if length == 4:
        assert info["layout"]["views"] == {"voices": start}
        assert "voices[" in code
        assert emission.bounds(info)["voices_LEN"] == 4
        assert emission.bounds(info)["voices_ORG"] == start
    else:
        assert not info["layout"]["views"]
        assert "voices" not in code
