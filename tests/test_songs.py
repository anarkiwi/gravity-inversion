"""Every song a tune's PSID header declares has its own header: init runs per song on the host
and the state it leaves goes in that song's .h, one .c lifted from them all."""

import pytest
from pypsid import parse_sid_header, write_psid

import sidtrace
from _lifts import TUNES
from transliterate import compile_prg, main, transliterate, write


@pytest.mark.slow
@pytest.mark.parametrize("translation", TUNES, indirect=True)
def test_header_per_song(translation):
    """The lift has a header per song the tune's own header declares, the start song's the
    one it returns."""
    _, unit = translation
    head = parse_sid_header(unit.psid)
    h, info = unit.header, unit.info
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


def test_compiler_inputs(tmp_path):
    """Both songs retain their own compiler inputs without producing reading copies."""
    source = tmp_path / "t.sid"
    source.write_bytes(
        write_psid(
            load=0x1000,
            init=0x1000,
            play=0x1002,
            songs=2,
            start_song=1,
            image=bytes.fromhex("4a 60 6901 8d00d4 60"),
        )
    )
    args = [
        str(source),
        str(tmp_path / "gen"),
        "--header",
        "t.h",
        "--song-builds",
        str(tmp_path),
    ]
    assert main([*args, "--no-reading"]) == 0
    songs = [tmp_path / "gen", tmp_path / "song1/gen"]
    inputs = {p: p.read_bytes() for d in songs for p in d.glob("*.[ch]")}
    for directory in songs:
        assert directory / "t_play.c" in inputs
        assert directory / "t.h" in inputs
        assert not (directory / "reading").exists()
    assert main(args) == 0
    assert all((d / "reading/t_play.c").is_file() for d in songs)
    assert all(p.read_bytes() == data for p, data in inputs.items())
