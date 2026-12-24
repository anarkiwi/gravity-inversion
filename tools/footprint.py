"""Per-byte check of a hand translation's data against the original's data footprint.

Each tune's generator maps the hand C's arrays to original addresses (`held(psid)`) and names
the other addresses it keeps as variables or in code (`named(psid)`); jennings coverage of the
original's runs gives the bytes it uses as data (docs/footprint.md).
"""

import argparse
import concurrent.futures
import hashlib
import importlib
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from awhbitahl.coverage import CoverageMap, READ, WRITE
from cloudchaymber.masks import mask
from dejennings.sections import runs
from vagrant_moses import memmap
from jennings.acme import read_symbol_list

from constructs import ROOT, load
from jennings_handler.playcoverage import code_bytes, coverage
from sidtrace import psid_parts, songs

IO, STACK, ZP = (memmap.IO_BASE, memmap.IO_LAST + 1), (0x100, 0x200), (0, 0x100)
CLEAN = {"extra": [], "missing": [], "overlap": []}


def instruction_bytes(data, cov):
    """Mask of the image's instruction bytes: jennings' listing from `cov`."""
    load_addr, _, _, image = psid_parts(data)
    return code_bytes(data, cov) & mask([(load_addr, load_addr + len(image))])


def run_coverage(data, frames, picked, jobs):
    """Cache reference runs only in a directory scoped to the emulator environment."""
    directory = os.getenv("GI_FOOTPRINT_CACHE")
    if not directory:
        return coverage(data, frames, picked, jobs, init=True)
    key = hashlib.sha256(data)
    key.update(json.dumps([frames, picked]).encode())
    path = Path(directory) / f"{key.hexdigest()}.npz"
    if path.is_file():
        return CoverageMap.load(path)
    result = coverage(data, frames, picked, jobs, init=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        result.save(staged)
        staged.replace(path)
    return result


class Original:  # pylint: disable=too-few-public-methods
    """Coverage flags, instruction and image masks of an original over its runs."""

    def __init__(self, tune_runs, jobs=4):
        """`tune_runs`: (PSID bytes, play calls per song, songs), each over `jobs` processes
        at once; init runs under coverage."""
        self.flags = np.zeros(0x10000, np.uint8)
        self.code = np.zeros(0x10000, bool)
        self.image = np.zeros(0x10000, bool)

        def one(run):
            data, frames, picked = run
            cov = run_coverage(data, frames, picked, jobs)
            return data, cov, instruction_bytes(data, cov)

        with concurrent.futures.ThreadPoolExecutor(len(tune_runs)) as ex:
            for data, cov, code in ex.map(one, tune_runs):
                self.flags |= cov.flags
                self.code |= code
                load_addr, _, _, image = psid_parts(data)
                self.image[load_addr : load_addr + len(image)] = True
        self.used = (self.flags & (READ | WRITE)) != 0
        self.used &= ~mask([IO, STACK])

    def footprint(self):
        """Mask of the original's data: non-instruction image bytes and bytes used as data."""
        return (self.image & ~self.code) | self.used


def address_mask(arrays):
    """Mask of {name: original addresses}."""
    out = np.zeros(0x10000, bool)
    for addrs in arrays.values():
        out[list(addrs)] = True
    return out


def check(orig, held, named):
    """Runs of held bytes outside the footprint (extra); of bytes read as data, outside zero
    page and the instruction bytes the original writes (its operand state), neither held
    nor named (missing); of held bytes also named (overlap)."""
    h, n = address_mask(held), address_mask(named)
    operands = orig.code & ((orig.flags & WRITE) != 0)
    read = orig.used & ((orig.flags & READ) != 0)
    return {
        "extra": runs(h & ~orig.footprint()),
        "missing": runs(read & ~mask([ZP]) & ~operands & ~h & ~n),
        "overlap": runs(h & n),
    }


def generator(tune):
    """The module of tunes/<tune>/gen_*.py."""
    path = next((ROOT / "tunes" / tune).glob("gen_*.py"))
    sys.path.insert(0, str(path.parent))
    return importlib.import_module(path.stem)


def labels(psid):
    """[ACME labels of the PSID file `psid`] where the build assembles it, else []."""
    path = psid.with_suffix(".labels")
    return [read_symbol_list(path.read_text(encoding="ascii"))] if path.exists() else []


def maps(tune, psid):
    """A tune's (held, named) {name: original addresses} for the PSID file `psid`, with its
    :func:`labels`."""
    extra = labels(psid)
    gen = generator(tune)
    return gen.held(psid.read_bytes(), *extra), gen.named(psid.read_bytes(), *extra)


def default_runs(tune):
    """(PSID path, runs) of a tune: every song for its construct map's frames."""
    path = ROOT / load(tune)["psid"]
    data = path.read_bytes()
    n = len(songs("all", data))
    return path, [(data, [load(tune)["frames"]] * n, list(range(n)))]


def report(tune, jobs=4):
    """check() of a tune's hand C over default_runs(), and its held byte count."""
    path, tune_runs = default_runs(tune)
    held, named = maps(tune, path)
    out = check(Original(tune_runs, jobs), held, named)
    out["held"] = int(address_mask(held).sum())
    return out


def fmt(intervals):
    """Runs as `$lo-$hi` text."""
    return " ".join(f"${lo:04X}-${hi - 1:04X}" for lo, hi in intervals) or "none"


def main(argv=None):
    """CLI entry point: report each tune's held bytes against its original's footprint."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tunes", nargs="+")
    ap.add_argument("--jobs", type=int, default=os.cpu_count())
    args = ap.parse_args(argv)
    results = {t: report(t, args.jobs) for t in args.tunes}
    for t, r in results.items():
        print(f"{t}: held {r['held']}; " + "; ".join(f"{k} {fmt(r[k])}" for k in CLEAN))
    return int(any(r[k] for r in results.values() for k in CLEAN))


if __name__ == "__main__":
    raise SystemExit(main())
