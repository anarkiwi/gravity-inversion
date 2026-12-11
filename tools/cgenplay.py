"""Translate a PSID's play with deity-informant's cgen and replay the C against the reference.

``python tools/cgenplay.py FILE.sid [--calls NAME:A*N,...] [-n N] [--volatile LO-HI]
[--overrun zero|last] [--proof] [-o DIR]``: init run on the machine and replayed, then play
(default init with the start song, then ``N`` plays), by ``harness.translate_and_replay``.
"""

import argparse
import sys
from pathlib import Path

from deity_informant.cgen import harness
from deity_informant.cgen.__main__ import addr_range
from pysidtracker.image import SidImage
from vagrant_moses.cgen import VOLATILE
from vagrant_moses.lift.devices import MODEL


def program(data):
    """``(image, entries, loaded, start)`` of PSID bytes ``data`` over zeros: entries
    ``[(pc, name)]`` init then play, the 0-based start song."""
    tune = SidImage.from_sid(data)
    h, load = tune.header, tune.load
    image = bytearray(0x10000)
    image[load : load + len(tune.image)] = tune.image
    entries = [(h.init_address or load, "init"), (h.play_address, "play")]
    return image, entries, (load, load + len(tune.image)), max(h.start_song - 1, 0)


def main(argv=None):
    """Command line: translate, compile, replay and report."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file")
    ap.add_argument(
        "--calls", default="", help="NAME:A*N,... (default init then N plays)"
    )
    ap.add_argument("-n", type=int, default=3000, help="play calls after init")
    ap.add_argument(
        "--volatile",
        action="append",
        type=addr_range,
        help="LO-HI (default the C64's I/O)",
    )
    ap.add_argument(
        "--sensitive", action="append", default=[], type=lambda s: int(s, 0)
    )
    ap.add_argument(
        "-o", "--out", default=".", help="directory for the .c, .h and library"
    )
    ap.add_argument("--overrun", choices=("trap", "zero", "last"), default="trap")
    ap.add_argument(
        "--proof", action="store_true", help="certify play's run facts first"
    )
    args = ap.parse_args(argv)
    image, entries, loaded, start = program(Path(args.file).read_bytes())
    calls = args.calls or f"init:{start},play:0*{args.n}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        r = harness.translate_and_replay(
            image,
            entries,
            args.volatile or list(VOLATILE),
            harness.parse_calls(calls, {name for _, name in entries}),
            out / Path(args.file).stem,
            init="init",
            sensitive=args.sensitive,
            loaded=loaded,
            overrun=args.overrun,
            proof=args.proof,
            devices=MODEL,
        )
    except ValueError as e:
        raise SystemExit(str(e)) from e
    traps = {
        k: (key[0], f"0x{key[1]:04X}") for k, key in sorted(r.info["traps"].items())
    }
    print(f".c bytes {len(r.c)}, .h bytes {len(r.h)}; traps {traps}")
    print(f"translate {r.seconds:.3f} s; {r.calls} calls identical to the reference")
    return 0


if __name__ == "__main__":
    sys.exit(main())
