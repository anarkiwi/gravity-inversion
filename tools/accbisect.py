"""Which certified access sites change a generated PRG's replay.

``accbisect.py PSID [--out DIR] [SIDTRACE ARGS...]``: where the PRG lifted with play's certified
accesses mismatches PSID's replay, halve the access sites left out of the native lift until the
fewest whose leaving out alone makes it match: the facts whose use breaks the lift.
"""

import argparse
import functools
import pathlib
import subprocess
import sys

from tqdm import tqdm

import transliterate
from deity_informant import wholeprog

SIDTRACE = pathlib.Path(__file__).resolve().with_name("sidtrace.py")


def fewest(sites, differs, progress=None):
    """The fewest of ``sites`` (sorted) whose leaving out makes ``differs(left_out)`` false,
    halving: the half whose leaving out does, else the whole when neither half alone does.
    """
    cur = list(sites)
    while len(cur) > 1:
        for part in (cur[: len(cur) // 2], cur[len(cur) // 2 :]):
            bad = differs(set(part))
            if progress is not None:
                progress.update()
            if not bad:
                cur = part
                break
        else:
            break
    return cur


class Lifter:
    """``transliterate.build`` of a PSID with some certified access sites left out of the
    native lift's ``ran_accesses``, replayed by tools/sidtrace.py with ``args``."""

    def __init__(self, psid, out, args):
        self.psid, self.out, self.args = psid, pathlib.Path(out), list(args)
        self.out.mkdir(parents=True, exist_ok=True)
        self.left_out, self.sites = set(), []
        self.native = wholeprog.lift

    def lift(self, *a, **k):
        """The native lift without the left-out sites' accesses."""
        acc = list(k.get("ran_accesses") or [])
        self.sites = sorted({(pc, store) for pc, store, _ in acc})
        k["ran_accesses"] = [e for e in acc if (e[0], e[1]) not in self.left_out]
        return self.native(*a, **k)

    def differs(self, left_out):
        """Whether the replay mismatches with ``left_out`` sites left out."""
        self.left_out = left_out
        prg = transliterate.build(self.psid.read_bytes(), self.out)[0]
        got = subprocess.run(
            [sys.executable, str(SIDTRACE), str(self.psid), str(prg), *self.args],
            capture_output=True,
            text=True,
            check=False,
        )
        return "MISMATCH" in got.stdout + got.stderr


def main(argv=None):
    """Bisect the sites; print the fewest."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("psid", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, default=pathlib.Path("out/accbisect"))
    args, rest = ap.parse_known_args(argv)
    lifter = Lifter(args.psid, args.out, rest)
    wholeprog.lift = functools.wraps(lifter.native)(lifter.lift)
    try:
        if not lifter.differs(set()):
            print("the replay matches with every site")
            return 0
        with tqdm(desc="bisect", unit="build") as progress:
            got = fewest(lifter.sites, lifter.differs, progress)
    finally:
        wholeprog.lift = lifter.native
    print("leaving out these alone matches:", [(f"${pc:04X}", st) for pc, st in got])
    return 0


if __name__ == "__main__":
    sys.exit(main())
