"""The overrun mirrors of a lift: where play's stores of variables are mirrored into tables.

``mirrors.py PSID``: lifts PSID (``transliterate.transliterate``) and prints the indexed sites
it clamps to their table's extent, each store's mirror decision (the span its table's reads
reach, the view written, or none) and the stores left unmirrored, which liftcheck fails.
"""

import argparse
import pathlib
import sys

from deity_informant.cgen import printer

import transliterate


class Recorder:
    """Each mirror decision of the printer's ``Module.mirror_view``: ``(lo, hi, last,
    view)``, the view None where no region or held span holds the span."""

    def __init__(self):
        self.seen = []
        self.native = printer.Module.mirror_view

    def __enter__(self):
        native, seen = self.native, self.seen

        def mirror_view(mod, span, last):
            got = native(mod, span, last)
            seen.append((span[0], span[1], last, got and got[0]))
            return got

        printer.Module.mirror_view = mirror_view
        return self

    def __exit__(self, *_):
        printer.Module.mirror_view = self.native


def lines(info, seen):
    """The report of lift ``info`` with ``seen`` mirror decisions (:class:`Recorder`)."""
    clamps = [c["site"] for c in info["extents"]["clamps"] if c["clamped"]]
    out = [f"clamped: {' '.join(clamps) or '-'}"]
    for lo, hi, last, view in sorted(set(seen)):
        out.append(f"span ${lo:04X}-${hi:04X} to ${last:04X}: {view or 'no view'}")
    unmirrored = " ".join(f"${pc:04X}" for pc in info["unmirrored"]) or "-"
    out.append(f"unmirrored: {unmirrored}")
    return out


def main(argv=None):
    """Lift and print the report; nonzero where a store is unmirrored."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("psid", type=pathlib.Path)
    args = ap.parse_args(argv)
    with Recorder() as rec:
        info = transliterate.transliterate(args.psid.read_bytes(), "gen.h")[2]
    print("\n".join(lines(info, rec.seen)))
    return 1 if info["unmirrored"] else 0


if __name__ == "__main__":
    sys.exit(main())
