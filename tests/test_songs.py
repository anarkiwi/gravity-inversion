"""Every song a tune's PSID header declares has its own header: init runs per song on the host
and the state it leaves goes in that song's .h, one .c lifted from them all."""

import functools

import pytest
from pysidtracker.header import parse_sid_header

from constructs import ROOT, load
from transliterate import transliterate

TUNES = ("commando", "incoherent", "automatas", "ghouls", "emomyst")


@functools.cache
def _psid(tune):
    return (ROOT / load(tune)["psid"]).read_bytes()


@functools.cache
def _translated(tune, songs):
    """(.h, info, 0-based start song) of the tune with its header declaring `songs` songs."""
    data = _psid(tune)
    head = parse_sid_header(data)
    data = head.replace(songs=songs).to_bytes() + data[head.data_offset :]
    _, h, info = transliterate(data, "gen.h")
    return h, info, head.start_song - 1


@pytest.mark.slow
@pytest.mark.parametrize("songs", [1, 3])
@pytest.mark.parametrize("tune", TUNES)
def test_header_per_song(tune, songs):
    """The lift has a header per declared song, the start song's the one it returns."""
    h, info, start = _translated(tune, songs)
    assert sorted(info["headers"]) == list(range(songs))
    assert h == info["headers"][start]
