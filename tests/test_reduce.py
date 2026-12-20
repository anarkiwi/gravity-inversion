"""Reduce a synthetic two-song player under a question about its lift."""

import json
import shlex
import sys
from pathlib import Path

from jennings.acme import assemble
from jennings_handler import cli

import ask
import fuzzplayer

PLAYER = """
init:
    tax
    lda offs,x
    sta off
    ldx #2
-   lda #0
    sta pos,x
    lda #1
    sta ctr,x
    dex
    bpl -
    lda #1
    sta tick
    rts
play:
    dec tick
    bne done
tempo lda #4
    sta tick
    ldx #2
voice dec ctr,x
    bne next
again lda start,x
    clc
    adc off
    adc pos,x
    tay
fetch lda seq,y
    cmp #$ff
    bne note
    lda #0
    sta pos,x
    beq again
note sta $d400,x
    lda dur,y
    sta ctr,x
    inc pos,x
next dex
    bpl voice
done rts
dead lda #7
    sta $d418
    rts
offs !byte 0, s3 - seq
start !byte 0, s1 - seq, s2 - seq
seq !byte $30, $31, $32, $33, $34, $ff
s1 !byte $40, $41, $42, $43, $44, $45, $46, $ff
s2 !byte $50, $51, $52, $ff
s3 !byte $60, $61, $62, $63, $64, $65, $66, $67, $68, $69, $6a, $ff
    !byte $70, $71, $72, $73, $74, $75, $76, $ff
    !byte $78, $79, $7a, $ff
dur !fill 40, 3
unused !byte 1, 2, 3, 4
off !byte 0
tick !byte 0
pos !byte 0, 0, 0
ctr !byte 0, 0, 0
pad !fill 6, 9
"""


def player():
    """(PSID, symbols) of the synthetic player with two songs."""
    return assemble(
        fuzzplayer.HEADER.replace("!be16 1,1", "!be16 2,1") + PLAYER + "\n}\n"
    )


def test_reduce_and_replay_under_question(tmp_path):
    """A reduction under ask retains a song access, and replays from the input."""
    psid, syms = player()
    src = tmp_path / "input.sid"
    src.write_bytes(psid)
    out = tmp_path / "small tune.sid"
    question = f"fact:load:{syms['fetch']}:{syms['seq']}@song"
    command = shlex.join([sys.executable, str(Path(ask.__file__)), "{}", question])
    args = ["reduce", str(src), str(out)]
    assert (
        cli.main(
            [*args, "--calls", "4096", "--passes", "one_song,trim", "--test", command]
        )
        == 0
    )
    path = out.with_suffix(".json")
    report = json.loads(path.read_text("utf-8"))
    assert report["after"] < report["before"]
    assert {step["pass"] for step in report["changes"]} == {"one_song", "trim"}
    reduced = out.read_bytes()
    assert len(reduced) < len(psid)
    assert ask.answer(ask.Stack(reduced), question)[0] == ask.YES
    replay = tmp_path / "replay.sid"
    assert cli.main(["reduce", str(src), str(replay), "--replay", str(path)]) == 0
    assert replay.read_bytes() == reduced
