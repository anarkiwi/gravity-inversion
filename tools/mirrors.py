"""The overrun mirrors of a lift: where play's stores of variables are mirrored into tables.

``mirrors.py PSID``: lifts PSID (``transliterate.transliterate``) and prints the indexed sites
it clamps to their table's extent, each store's mirror (darc-cyty's decision, from the lift's
``info["extents"]["mirrors"]``: the span its table's reads reach and the view the ``.c``
writes, or none) and the stores left unmirrored, which liftcheck fails.
"""

import argparse
import pathlib
import sys

import transliterate


def lines(info):
    """The report of lift ``info``."""
    ext = info["extents"]
    clamps = [c["site"] for c in ext["clamps"] if c["clamped"]]
    out = [f"clamped: {' '.join(clamps) or '-'}"]
    for m in ext.get("mirrors", ()):
        (lo, hi), (b0, b1) = m["span"], m["bytes"]
        out.append(
            f"span ${lo:04X}-${hi:04X} store ${m['store']:04X} of ${b0:04X}-${b1:04X}: "
            f"{m['view'] or 'no view'}"
        )
    unmirrored = " ".join(f"${pc:04X}" for pc in info["unmirrored"]) or "-"
    out.append(f"unmirrored: {unmirrored}")
    return out


def main(argv=None):
    """Lift and print the report; nonzero where a store is unmirrored."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("psid", type=pathlib.Path)
    args = ap.parse_args(argv)
    info = transliterate.transliterate(args.psid.read_bytes(), "gen.h")[2]
    print("\n".join(lines(info)))
    return 1 if info["unmirrored"] else 0


if __name__ == "__main__":
    sys.exit(main())
