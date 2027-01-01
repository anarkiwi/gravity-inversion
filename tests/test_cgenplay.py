"""sidlifter/cgenplay.py: a PSID's play translated and replayed against the reference."""

import pytest
from pypsid import write_psid

from sidlifter import cgenplay

# init $1000: STA $2000; RTS; play $1004: LDA $2000; STA $D400; INC $2000; RTS
CODE = bytes.fromhex("8d0020 60 ad0020 8d00d4 ee0020 60")


def _sid(tmp_path, songs=3, start=2):
    path = tmp_path / "t.sid"
    path.write_bytes(
        write_psid(
            load=0x1000,
            init=0x1000,
            play=0x1004,
            image=CODE,
            songs=songs,
            start_song=start,
        )
    )
    return path


def test_program_places_the_tune():
    """The image holds the body at its load address; entries init then play; the start song
    0-based."""
    image, entries, loaded, start = cgenplay.program(
        write_psid(
            load=0x1000, init=0x1000, play=0x1004, image=CODE, songs=3, start_song=2
        )
    )
    assert image[0x1000 : 0x1000 + len(CODE)] == CODE and not any(image[:0x1000])
    assert entries == [(0x1000, "init"), (0x1004, "play")]
    assert loaded == (0x1000, 0x1000 + len(CODE)) and start == 1


def test_replays_the_start_song(tmp_path, capsys):
    """Init with the start song, then the plays, are identical to the reference."""
    assert (
        cgenplay.main([str(_sid(tmp_path)), "-n", "5", "-o", str(tmp_path / "o")]) == 0
    )
    out = capsys.readouterr().out
    assert "6 calls identical to the reference" in out
    assert (tmp_path / "o" / "t.c").exists() and (tmp_path / "o" / "t.h").exists()


def test_one_song_per_replay(tmp_path):
    """Init called with two songs in one replay is refused."""
    with pytest.raises(SystemExit, match="one init argument per replay"):
        cgenplay.main(
            [
                str(_sid(tmp_path)),
                "--calls",
                "init:0,init:1,play:0",
                "-o",
                str(tmp_path),
            ]
        )


def test_start_states_of_the_init_argument(tmp_path):
    """Init's start state is the one its argument leaves; with no init call, argument 0."""
    image, entries, _, _ = cgenplay.program(_sid(tmp_path).read_bytes())
    (s,) = cgenplay.start_states(image, entries, [], [("init", 2), ("play", 0)])
    assert s.label == 2 and s.memory[0x2000] == 2
    (s,) = cgenplay.start_states(image, entries, [], [("play", 0)])
    assert s.label == 0 and s.memory[0x2000] == 0


def test_replays_with_proof(tmp_path, capsys):
    """With --proof play's certified run facts are given to the translation."""
    sid = str(_sid(tmp_path))
    assert cgenplay.main([sid, "-n", "5", "--proof", "-o", str(tmp_path / "o")]) == 0
    assert "6 calls identical to the reference" in capsys.readouterr().out
