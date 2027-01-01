"""Report certified table views, overlapping stores and reads beyond the address space.

``mirrors.py PSID`` uses the memory analysis that bounds frontier synthesis. A view is
evidence from certified accesses. The portable emitter may store the bytes in one array.
"""

import argparse
import pathlib
import sys

from deity_informant_memory import cells

from sidlifter import transliterate


def lines(report):
    """List each store and the certified load with which its bytes overlap."""
    out = []
    for mirror in report["mirrors"]:
        (lo, hi), (b0, b1) = mirror["span"], mirror["bytes"]
        reach = "whole" if mirror["always"] else "partial"
        out.append(
            f"span ${lo:04X}-${hi:04X} read ${mirror['load']:04X} "
            f"store ${mirror['pc']:04X} of ${b0:04X}-${b1:04X}: {reach}"
        )
    past = " ".join(f"${pc:04X}" for pc in report["unmirrorable"]) or "-"
    out.append(f"reads past address space: {past}")
    return out


def main(argv=None):
    """Report the certified views, returning nonzero on an out-of-range read."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("psid", type=pathlib.Path)
    args = ap.parse_args(argv)
    keep = {}
    transliterate.transliterate(args.psid.read_bytes(), "gen.h", keep=keep)
    if keep.get("layout") is None:
        raise SystemExit("no certified memory layout")
    report = cells.cells(keep["layout"]).json()
    print("\n".join(lines(report)))
    return int(bool(report["unmirrorable"]))


if __name__ == "__main__":
    sys.exit(main())
