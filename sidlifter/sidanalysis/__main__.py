# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey).
"""Command line for the SID analyses of generated C."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from c_clearly.census import Unit

from sidlifter.sidanalysis import recurrences, sidstate, sidtaint


def _arguments(argv):
    ap = argparse.ArgumentParser(prog="python -m sidlifter.sidanalysis")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("taint", "propagate SID register bits to play dependencies"),
        ("recurrences", "identify repeated SID arithmetic and controlling state"),
    ):
        taint = sub.add_parser(name, help=help_text)
        taint.add_argument("file", metavar="FILE.c")
        taint.add_argument(
            "-I", dest="include", action="append", default=[], metavar="DIR"
        )
        taint.add_argument(
            "--exclude-unresolved",
            action="store_true",
            help="skip unknown voice offsets",
        )
        taint.add_argument("--format", choices=("json", "c"), default="json")
        taint.add_argument("--entry", default="cgen_play")
    state = sub.add_parser("state", help="recover player state and display aliases")
    state.add_argument("file", type=Path, metavar="PLAY.c")
    state.add_argument(
        "--state",
        type=Path,
        metavar="STATE.c",
        help="append generated state definitions for analysis",
    )
    state.add_argument("-I", dest="include", action="append", default=[])
    state.add_argument("--entry", default="cgen_play")
    state.add_argument("--exclude-unresolved", action="store_true")
    state.add_argument("--format", choices=("json", "preview", "c"), default="json")
    return ap.parse_args(argv)


def _state(args):
    """Analyse a split player in a temporary translation unit with its original headers."""
    with TemporaryDirectory() as scratch:
        path = args.file
        include = list(args.include)
        if args.state:
            path = Path(scratch) / "combined.c"
            play = args.file.read_bytes()
            path.write_bytes(play + b"\n" + args.state.read_bytes())
            include[:0] = [args.file.parent, args.state.parent]
        unit = Unit(path, args=[f"-I{d}" for d in include])
        display, summary = sidstate.recover(
            unit, args.entry, trusted=args.exclude_unresolved
        )
        if args.format != "json":
            if args.format == "c":
                display = sidstate.annotate(unit, summary)
            if args.state:
                display = b"\n".join(display.split(b"\n")[: play.count(b"\n") + 1])
            sys.stdout.buffer.write(display)
        else:
            print(json.dumps(summary, indent=2))
    return 0


def _analysis(args):
    unit = Unit(args.file, args=[f"-I{d}" for d in args.include])
    analysis = recurrences if args.command == "recurrences" else sidtaint
    data = analysis.analyze(unit, args.entry, trusted=args.exclude_unresolved)
    if args.format == "c":
        sys.stdout.buffer.write(analysis.annotate(unit, data))
    else:
        print(json.dumps(data, indent=2))
    return 0


def main(argv=None):
    """Run a subcommand and return its exit status."""
    args = _arguments(argv)
    return _state(args) if args.command == "state" else _analysis(args)


if __name__ == "__main__":
    sys.exit(main())
