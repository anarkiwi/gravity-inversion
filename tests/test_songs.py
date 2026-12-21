"""Every song a tune's PSID header declares has its own header: init runs per song on the host
and the state it leaves goes in that song's .h, one .c lifted from them all."""

import pytest
from pypsid import parse_sid_header, write_psid

import sidtrace
from constructs import ROOT, load
from transliterate import compile_prg, transliterate, write

TUNES = ("commando", "incoherent", "automatas", "ghouls", "emomyst")


@pytest.mark.slow
@pytest.mark.parametrize("tune", TUNES)
def test_header_per_song(tune):
    """The lift has a header per song the tune's own header declares, the start song's the
    one it returns."""
    data = (ROOT / load(tune)["psid"]).read_bytes()
    head = parse_sid_header(data)
    _, h, info = transliterate(data, "gen.h")
    assert sorted(info["headers"]) == list(range(head.songs))
    assert h == info["headers"][head.start_song - 1]


@pytest.mark.parametrize("split", [False, True])
def test_play_status(tmp_path, split):
    """Init sets carry from the song number or unconditionally in the variant.
    Play uses that carry in ADC before writing the SID."""

    def player(init):
        return write_psid(
            load=0x1000,
            init=0x1000,
            play=0x1002,
            songs=2,
            start_song=2,
            image=bytes.fromhex(init + "60 6901 8d00d4 60"),
        )

    c, h, info = transliterate(
        player("4a"), "gen.h", split=split, variants=[player("38")]
    )
    assert h == info["headers"][1]
    for label, expected in [(0, 1), (1, 2), ((0, 0), 2)]:
        paths = write(tmp_path, c, info["headers"][label], "gen.h")
        prg = compile_prg(paths)
        assert sidtrace.trace_prg(prg, 1)[1] == [(0, expected)]
