"""Profile DI's certified C lift of flat PSIDs, by input, table mode and phase."""

import argparse
import cProfile
import functools
import json
import pathlib
import subprocess
import sys
import time

from deity_informant import batch, cgen, profiling
from deity_informant.cgen import infojson
from deity_informant.smc import exercise
from pypsid import SidFile
from tqdm import tqdm

from sidlifter import runscope, scorecard, transliterate

MODES = ("detected", "oracle", "none")


def psid_of(tune):
    """Parse PATH or NAME=PATH without opening the input in the parent process."""
    label, sep, path = tune.partition("=")
    path = pathlib.Path(path if sep else tune)
    name = label if sep else path.stem
    if not name or name in (".", "..") or name != pathlib.Path(name).name:
        raise ValueError(f"invalid output name {name!r}")
    return name, path


def translate(psid, tables, args):
    """Certify one song and lift the same init and play entries as the scorecard."""
    sid = SidFile.parse(psid)
    song = args.song or sid.header.start_song
    image, init, play, loaded, profile = scorecard.psid_image(sid, song)
    inputs = exercise.prepare(
        image,
        init,
        play,
        loaded,
        _calls(psid, song, args),
        initial=song - 1,
        volatile=profile.volatile,
        devices=profile.model,
        tables=tables,
    )
    return cgen.translate(
        image,
        [(play, "play")],
        profile.volatile,
        translation=inputs,
        output=cgen.Output(header="gen.h"),
    )


def _calls(psid, song, args):
    if args.calls is not None or args.scope != runscope.LENGTH:
        return args.calls
    count = runscope.documented(psid, song - 1, args.hvsc)
    if not count:
        raise ValueError(f"no documented length for song {song}")
    return count


def one(name, psid, mode, args, clock):
    """Collect a translation, phase costs and reproducible comparison files."""
    tables = transliterate.tables_arg(
        args.oracle / f"{name}.json" if mode == "oracle" else mode
    )
    prof = cProfile.Profile() if args.cprofile else None
    t = time.perf_counter()
    if prof:
        prof.enable()
    try:
        c, h, info = translate(psid, tables, args)
    finally:
        if prof:
            prof.disable()
    if prof:
        prof.dump_stats(str(args.cprofile / f"{name}-{mode}.pstats"))
    out = {"wall": round(time.perf_counter() - t, 3), **clock.report()}
    out["times"] = {k: round(v, 3) for k, v in info.get("times", {}).items()}
    for i, phases in enumerate(clock.native):
        out[f"native{i}"] = phases
    for i, counts in enumerate(clock.cost):
        out[f"cost{i}"] = counts
    out["relift"] = clock.changed()
    folds = info.get("provenance", {}).get("classes")
    return (
        out,
        c,
        h,
        *(
            json.dumps(infojson.plain(value))
            for value in (clock.extents, clock.facts, folds)
        ),
    )


#: The files of a lift :func:`same` writes and compares.
OUTPUTS = ("gen.c", "gen.h", "extents.json", "facts.json", "folds.json")


def same(texts, out, against):
    """Write ``texts`` (one per :data:`OUTPUTS`) into ``out`` where given; whether they are
    byte-identical to ``against``'s (None without one)."""
    if out:
        out.mkdir(parents=True, exist_ok=True)
        for f, text in zip(OUTPUTS, texts):
            (out / f).write_text(text, encoding="utf-8")
    if not against:
        return None
    return all(
        (against / f).read_bytes() == text.encode("utf-8")
        for f, text in zip(OUTPUTS, texts, strict=True)
    )


def _sample(args, path, name, mode):
    out = args.pyspy / f"{name}-{mode}.txt"
    cmd = ["py-spy", "record", "--native", "--format", "raw", "--rate", str(args.rate)]
    cmd += [
        "-o",
        str(out),
        "--",
        sys.executable,
        "-m",
        "sidlifter.liftime",
        f"{name}={path}",
    ]
    cmd += ["--modes", mode, "--workers", "1"]
    for key in ("song", "oracle", "scope", "calls", "hvsc"):
        if (value := getattr(args, key)) is not None:
            cmd += ["--" + key, str(value)]
    spy = subprocess.run(cmd, check=False, capture_output=True)
    if spy.returncode:
        return f"py-spy exited {spy.returncode}: {spy.stderr.decode()[-200:]}"
    return None


def _measure(job, *, args):
    """Keep tune bytes, clock snapshots and generated files in the lifting process."""
    (name, path), mode = job
    run = f"{name}/{mode}"
    try:
        psid = path.read_bytes()
        with profiling.measure() as clock:
            got, *texts = one(name, psid, mode, args, clock)
        where = [d / name / mode if d else None for d in (args.out, args.against)]
        got["identical"] = same(texts, *where)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return run, {"error": f"{type(exc).__name__}: {exc}"}, None
    return run, got, _sample(args, path, name, mode) if args.pyspy else None


def _destinations(args, jobs):
    for (name, _), mode in jobs:
        if args.out:
            yield (args.out / name / mode).resolve()
        if args.cprofile:
            yield (args.cprofile / f"{name}-{mode}.pstats").resolve()
        if args.pyspy:
            yield (args.pyspy / f"{name}-{mode}.txt").resolve()


def _arguments(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tunes", nargs="+", type=psid_of, metavar="[NAME=]PATH")
    ap.add_argument(
        "--song", type=int, help="one-based song number (default: PSID start song)"
    )
    ap.add_argument(
        "--oracle", type=pathlib.Path, help="directory of NAME.json table declarations"
    )
    ap.add_argument("--modes", default="detected", help=f"comma-separated, of {MODES}")
    ap.add_argument("--json", type=pathlib.Path, help="write the results as JSON")
    ap.add_argument(
        "--cprofile", type=pathlib.Path, help="a pstats file per lift into DIR"
    )
    ap.add_argument(
        "--pyspy", type=pathlib.Path, help="each lift under py-spy into DIR"
    )
    ap.add_argument("--rate", type=int, default=250, help="py-spy samples per second")
    ap.add_argument("--out", type=pathlib.Path, help="write DIR/<tune>/<mode>/ OUTPUTS")
    ap.add_argument(
        "--against", type=pathlib.Path, help="compare with DIR/<tune>/<mode>"
    )
    ap.add_argument(
        "--scope", choices=runscope.MODES, help="the calls the facts hold over"
    )
    ap.add_argument("--calls", type=int, help="the calls played from each start state")
    ap.add_argument(
        "--hvsc", type=pathlib.Path, help="HVSC root, for the songs' documented lengths"
    )
    batch.add_arguments(ap, default=1)
    args = ap.parse_args(argv)
    modes = args.modes.split(",")
    if not set(modes).issubset(MODES):
        ap.error(f"expected modes from {MODES}")
    if "oracle" in modes and args.oracle is None:
        ap.error("oracle mode requires --oracle DIR")
    if args.scope == "length" and args.calls is None and args.hvsc is None:
        ap.error("length scope requires --calls or --hvsc")
    if args.calls is not None and args.calls < 1:
        ap.error("--calls must be positive")
    if args.song is not None and args.song < 1:
        ap.error("--song must be positive")
    if args.out and args.against and args.out.resolve() == args.against.resolve():
        ap.error("--out would overwrite --against")
    jobs = [(t, m) for t in args.tunes for m in modes]
    del args.tunes
    for d in (args.cprofile, args.pyspy):
        if d:
            d.mkdir(parents=True, exist_ok=True)
    if args.workers != 1:
        paths = list(_destinations(args, jobs))
        if len(paths) != len(set(paths)):
            tqdm.write("Repeated output paths, running lifts serially", file=sys.stderr)
            args.workers = 1
    return args, jobs


def main(argv=None):
    """Profile each lift and report failed or changed outputs."""
    args, jobs = _arguments(argv)
    results = {}
    measure = functools.partial(_measure, args=args)
    for run, got, warning in batch.run(measure, jobs, args=args, unit="lift"):
        results[run] = got
        if "error" in got:
            tqdm.write(f"{run}: {got['error']}")
            continue
        tqdm.write(
            f"{run}: {got['wall']:.2f}s, identical {got['identical']}, relift {got['relift']}"
        )
        if warning:
            tqdm.write(f"{run}: {warning}")
    print(profiling.table(results))
    if args.against:
        differ = [run for run, r in results.items() if not r.get("identical")]
        print(
            f"identical to {args.against}: {len(results) - len(differ)}/{len(results)}",
            differ,
        )
    if args.json:
        args.json.write_text(json.dumps(results, indent=1), encoding="utf-8")

    return int(
        any("error" in row or row["identical"] is False for row in results.values())
    )


if __name__ == "__main__":
    raise SystemExit(main())
