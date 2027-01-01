"""Lift a tune with each table layout and compare the lifts (docs/validation.md, *Table layouts*).

tablecompare.py TUNE... [--modes detected,oracle,none] [--frames N] [--jobs J] [--json PATH]:
per layout, liftcheck's results, the readability census, the extents and their overrun sites.
"""

import argparse
import concurrent.futures
import json
import multiprocessing
import pathlib
import re
import subprocess
import sys
import tomllib

from tqdm import tqdm
from c_clearly.adapter import adapter

from sidlifter import (
    accessors,
    liftcheck,
    tabletruth,
    transliterate,
)
from sidlifter.constructs import ROOT, load

OUT = ROOT / "out" / "tablecompare"
MODES = ("detected", "oracle", "none")
#: The readability ratchet's census options (virtuous-cycles.toml).
READABILITY = next(
    m["options"]
    for m in tomllib.loads((ROOT / "virtuous-cycles.toml").read_text("utf-8"))["metric"]
    if m["name"] == "readability"
)
#: liftcheck's measures the comparison shows.
LIFTCHECK = (
    "unbounded",
    "noset",
    "unmirrored",
    "effects",
    "orbit",
    "werror",
    "sidtrace",
)
#: The rows of the comparison: (key, label).
ROWS = (
    ("objects", "extent objects"),
    ("overruns", "overrun sites"),
    ("diagnostics", "declared diagnostics"),
    *(m for m in liftcheck.MEASURES if m[0] in LIFTCHECK),
    ("raw-memory", "raw-memory"),
    ("opaque-name", "opaque-name"),
    ("opacity", "opacity"),
    ("cognitive-complexity", "cognitive complexity"),
    ("size", "size"),
    ("locals", "locals"),
    ("goto", "gotos"),
    ("effect-in-condition", "effect-in-condition"),
    ("assignment-in-if", "assignment-in-if"),
    ("raw-hardware", "raw-hardware"),
    ("status-call", "status-call"),
    ("prg", "PRG bytes"),
)
#: A tune Makefile's own C flags (common.mk ``CFLAGS_TUNE``).
CFLAGS_TUNE = re.compile(r"^CFLAGS_TUNE\s*:?=(.*)$", re.M)
#: common.mk's C flags beside sidlifter/c64/mos.cfg's, which `transliterate.compile_prg` passes.
WARNINGS = ("-Wall", "-Wextra", "-Werror")


def tables_of(tune, mode):
    """`transliterate`'s `tables` of `mode` for `tune`: ``oracle`` its truth's declared
    layout (``tabletruth.export``), else ``tables_arg``'s."""
    if mode == "oracle":
        return tabletruth.export(tune)
    return transliterate.tables_arg(mode)


def readability(psid, tables, out, name):
    """The readability census of `psid`'s lift with `tables` as one file (`out`/<name>.c),
    as the ratchet reads it: each class and measure, and opacity beside its components.
    """
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    c, h, _ = transliterate.transliterate(psid, f"{name}.h", tables=tables)
    (out / f"{name}.h").write_text(h, encoding="utf-8")
    (out / f"{name}.c").write_text(c, encoding="utf-8")
    combine = READABILITY["combine"]
    options = {
        **READABILITY,
        "files": [str(accessors.copy_typed(out / f"{name}.c", out / "typed"))],
        "include": [str(out), str(transliterate.DRIVER)],
        "combine": {k: w for k, w in combine.items() if k != "opacity"},
    }
    got = {k.split(":", 1)[1]: v for k, v in adapter(options).items()}
    got["opacity"] = sum(w * got.get(k, 0) for k, w in combine["opacity"].items())
    return got


def cflags_tune(tune):
    """The C flags `tune`'s Makefile adds to common.mk's (``CFLAGS_TUNE``)."""
    m = CFLAGS_TUNE.search((ROOT / "tunes" / tune / "Makefile").read_text("utf-8"))
    return tuple(m[1].split()) if m else ()


def prg_bytes(tune, lift):
    """Bytes of the PRG of the lift in directory `lift` built as common.mk builds a tune's
    ``build/gen.prg`` (its flags and the tune's), the size `sidlifter/prgsize.py` measures; None
    where that build fails."""
    units = liftcheck.units(pathlib.Path(lift))
    flags = (*WARNINGS, *cflags_tune(tune))
    try:
        return transliterate.compile_prg(units, "prg", flags).stat().st_size
    except subprocess.CalledProcessError:
        return None


def extents_summary(ext):
    """``{objects, overruns, diagnostics, sites, why}`` of a lift's ``info["extents"]`` (None
    with no table detection): its counts, overrun sites and diagnostics."""
    if ext is None:
        return {"objects": 0, "overruns": 0, "diagnostics": 0, "sites": [], "why": []}
    sites = sorted(
        (r for o in ext["objects"] for r in o["overruns"]),
        key=lambda r: (r["pc"], r["store"]),
    )
    why = ext.get("diagnostics", [])
    return {
        "objects": len(ext["objects"]),
        "overruns": len(sites),
        "diagnostics": len(why),
        "sites": sites,
        "why": why,
    }


def compare(tune, mode, frames, out=OUT):
    """The measures of `tune` lifted with table layout `mode` into `out`/<tune>/<mode>."""
    psid = (ROOT / load(tune)["psid"]).read_bytes()
    tables = tables_of(tune, mode)
    d = pathlib.Path(out) / tune / pathlib.Path(mode).stem
    got, _ = liftcheck.check(psid, d / "lift", frames, tables=tables)
    ext = json.loads((d / "lift" / "extents.json").read_text("utf-8"))
    got.update(extents_summary(ext))
    got["prg"] = prg_bytes(tune, d / "lift")
    got.update(readability(psid, tables, d / "readability", tune))
    return got


def site(r):
    """An overrun site (``extents.Overrun.json``) as one line: instruction, extent, the
    addresses past it and the last byte its proven index reaches."""
    first, last, n = r["past"]
    kind = "W" if r["store"] else "R"
    lo, hi = r["extent"]
    return (
        f"{kind}${r['pc']:04X} base ${r['base']:04X} extent ${lo:04X}..${hi:04X} "
        f"past ${first:04X}..${last:04X} ({n}) reach ${r['reach']:04X}"
    )


def report(tune, got):
    """`tune`'s comparison `got` (``{mode: measures}``) as markdown: the measures by mode,
    then each mode's diagnostics and overrun sites."""
    modes = list(got)
    lines = [f"### {tune}", "", "| | " + " | ".join(modes) + " |"]
    lines.append("| --- |" + " --- |" * len(modes))
    for k, label in ROWS:
        cells = " | ".join(str(got[m].get(k, "-")) for m in modes)
        lines.append(f"| {label} | {cells} |")
    for m in modes:
        lines += ["", f"{m}:"]
        lines += [f"- {d['kind']} {d['site']}: {d['detail']}" for d in got[m]["why"]]
        lines += [f"- {site(r)}" for r in got[m]["sites"]]
    return "\n".join(lines)


def run(work, frames, out, jobs):
    """Yield ``((tune, mode), measures)`` of each of `work` as its lift is compared, `jobs`
    at once (one: in this process)."""
    if jobs == 1:
        for t, m in work:
            yield (t, m), compare(t, m, frames, out)
        return
    ctx = multiprocessing.get_context("forkserver")
    with concurrent.futures.ProcessPoolExecutor(jobs, ctx) as pool:
        futs = {pool.submit(compare, t, m, frames, out): (t, m) for t, m in work}
        for fut in concurrent.futures.as_completed(futs):
            yield futs[fut], fut.result()


def main(argv=None):
    """CLI: compare every tune's lifts by table layout, print a report per tune."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tunes", nargs="+")
    ap.add_argument("--modes", default=",".join(MODES), help="comma-separated layouts")
    ap.add_argument("--frames", type=int, default=3000)
    ap.add_argument("--jobs", type=int, default=1, help="lifts compared at once")
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    ap.add_argument("--json", type=pathlib.Path, help="write every measure here")
    args = ap.parse_args(argv)
    modes = args.modes.split(",")
    work = [(t, m) for t in args.tunes for m in modes]
    got = {t: {} for t in args.tunes}
    done = run(work, args.frames, args.out, args.jobs)
    for (t, m), measures in tqdm(
        done, total=len(work), desc="tablecompare", unit="lift"
    ):
        got[t][m] = measures
    for t in args.tunes:
        print(report(t, {m: got[t][m] for m in modes}) + "\n")
    if args.json:
        args.json.write_text(json.dumps(got, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
