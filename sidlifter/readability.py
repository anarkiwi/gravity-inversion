"""Generate the C the readability census ratchets (docs/readability.md): each tune's and fuzz
player's translation written to out/readability/<name>.c and .h; with ``--report`` the
targets' values against their budgets (``virtuous-cycles -m readability report``), failing
where one is worse."""

import argparse
import concurrent.futures
import multiprocessing
import os
import pathlib
import subprocess
import sys

from tqdm import tqdm

from sidlifter import (
    accessors,
    memorysites,
    reading,
)
from sidlifter.constructs import ROOT
from sidlifter.residue import FUZZ, TUNES, target
from sidlifter.transliterate import transliterate

OUT = ROOT / "out" / "readability"
#: The metrics counted over the generated C.
METRICS = [x for m in ("readability", "bytewise", "wordmath") for x in ("-m", m)]


def lift(name, out=OUT, *, annotate=True):
    """Write target ``name``'s translation to ``out``/<name>.c and .h, and the copies the
    ratchets count to ``out``/typed and ``out``/bytes; the .c path and the translation's info.
    """
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    keep = {}
    c, h, info = transliterate(
        target(name)[0], f"{name}.h", info_path=out / f"{name}.info.json", keep=keep
    )
    (out / f"{name}.h").write_text(h, encoding="utf-8")
    path = out / f"{name}.c"
    path.write_text(c, encoding="utf-8")
    accessors.copy_typed(path, out / "typed")
    accessors.copy_bytes(path, out / "bytes", info)
    memorysites.save(path, keep.get("layout"))
    if annotate:
        reading.emit(path, info=info)
    return path, info


def generate(name, out=OUT, *, annotate=True):
    """:func:`lift`'s .c path."""
    return lift(name, out, annotate=annotate)[0]


def report_rows(text, names):
    """The rows of a ``virtuous-cycles`` readability report ``text`` of targets ``names``
    (``readability <name>:<class> <value> <budget> <verdict>``) and whether one is worse.
    """
    rows = [
        line
        for line in text.splitlines()
        if len(line.split()) > 1 and line.split()[1].split(":")[0] in names
    ]
    return rows, any(line.split()[-1] == "worse" for line in rows)


def report(names):
    """Print targets ``names``' readability values against their budgets; whether all hold."""
    got = subprocess.run(
        ["virtuous-cycles", "-q", *METRICS, "report"],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    rows, worse = report_rows(got.stdout, set(names))
    print("\n".join(rows))
    return not worse


def main(argv=None):
    """Generate every target (default: each tune and fuzz player)."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("targets", nargs="*", help="tune or fuzz-<style>-<seed>")
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    ap.add_argument("-j", "--jobs", type=int, default=len(os.sched_getaffinity(0)))
    ap.add_argument(
        "--no-reading",
        action="store_true",
        help="omit annotated copies for metric runs",
    )
    ap.add_argument(
        "--report", action="store_true", help="print the targets' values against budget"
    )
    args = ap.parse_args(argv)
    names = args.targets or list(TUNES + FUZZ)
    ctx = multiprocessing.get_context("forkserver")
    with concurrent.futures.ProcessPoolExecutor(
        min(args.jobs, len(names)), ctx
    ) as pool:
        jobs = [
            pool.submit(generate, n, args.out, annotate=not args.no_reading)
            for n in names
        ]
        done = concurrent.futures.as_completed(jobs)
        for job in tqdm(done, total=len(jobs), desc="readability C", unit="lift"):
            job.result()
    return 0 if not args.report or report(names) else 1


if __name__ == "__main__":
    sys.exit(main())
