"""Every song a tune's PSID header declares has its own header: init runs per song on the host
and the state it leaves goes in that song's .h, one .c lifted from them all."""

import pytest
from pysidtracker.header import parse_sid_header

from constructs import ROOT, load
from transliterate import transliterate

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
