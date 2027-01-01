"""Translate a PSID's play with deity-informant's cgen and replay the C against the reference.

``python -m sidlifter.cgenplay FILE.sid [--calls NAME:A*N,...] [-n N] [--volatile LO-HI]
[--proof] [-o DIR]``: init run on the machine and replayed, then play
(default init with the start song, then ``N`` plays), by ``harness.translate_and_replay``.
"""

import argparse
import sys
from pathlib import Path

from deity_informant_evidence import provenance, runfacts
from deity_informant.cgen import Translation, harness
from deity_informant.cgen.__main__ import addr_range
from pysidtracker.image import SidImage
from vagrant_moses.memmap import VOLATILE
from sidlifter.c64host.devices import MODEL


def program(data):
    """``(image, entries, loaded, start)`` of PSID bytes ``data`` over zeros: entries
    ``[(pc, name)]`` init then play, the 0-based start song."""
    tune = SidImage.from_sid(data)
    h, load = tune.header, tune.load
    image = bytearray(0x10000)
    image[load : load + len(tune.image)] = tune.image
    entries = [(h.init_address or load, "init"), (h.play_address, "play")]
    return image, entries, (load, load + len(tune.image)), max(h.start_song - 1, 0)


def start_states(image, entries, volatile, calls):
    """The :class:`~deity_informant_evidence.provenance.State` init (the first of `entries`)
    leaves on
    `image` for the one argument `calls` give it (0 where they give none)."""
    accs = sorted({a for name, a in calls if name == "init"})
    if len(accs) > 1:
        raise ValueError(f"one init argument per replay: init is called with {accs}")
    return provenance.starts(bytes(image), entries[0][0], volatile, accs or None)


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
    ap.add_argument(
        "--proof", action="store_true", help="certify play's run facts first"
    )
    args = ap.parse_args(argv)
    image, entries, loaded, start = program(Path(args.file).read_bytes())
    calls = harness.parse_calls(
        args.calls or f"init:{start},play:0*{args.n}", {name for _, name in entries}
    )
    volatile = args.volatile or list(VOLATILE)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        states = start_states(image, entries, volatile, calls)
        r = harness.translate_and_replay(
            image,
            entries,
            volatile,
            calls,
            out / Path(args.file).stem,
            sensitive=args.sensitive,
            translation=Translation(
                iterator=True,
                prologue="init",
                loaded=loaded,
                states=states,
                proof=(
                    runfacts.certify(
                        [s.memory for s in states], entries[1][0], volatile
                    )
                    if args.proof
                    else None
                ),
                devices=MODEL,
            ),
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
