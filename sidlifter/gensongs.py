"""Seeded GoatTracker 2 songs packed with the real playroutine, as PSIDs with their layout.

gensongs.py generate|check-a|check-b|certify|summary|smoke DIR [options]: generate songs
into DIR, run check A, check B or the certify timing on them, print the summary, or all of
it on a few tiny songs (docs/gensongs.md).
"""

import argparse
import hashlib
import json
import os
import pathlib
from dataclasses import dataclass

from pygoattracker import gt2defines
from pygoattracker.gensongs import SIZES, song as generated_song, sweep
from pygoattracker.gt2defines import FEATURES, SWITCHES, closure, uses
from tqdm import tqdm

from sidlifter import (
    gtpack,
    songchecks,
)


def tailored(song):
    """The defines greloc builds `song`'s playroutine with (pygoattracker's
    ``gt2defines.tailored``), but for NOEFFECTS, left 0 (docs/gensongs.md)."""
    out = gt2defines.tailored(song)
    del out["NOEFFECTS"]
    return out


#: The full-featured build: every feature's code, whatever a song uses.
FULL = dict.fromkeys(SWITCHES, 0) | {"NUMSONGS": 3}


@dataclass(frozen=True)
class Spec:
    """One generated song: its `size` class, the `features` it uses, its `build` (tailored
    or full), and the `seed` and `index` its random stream is drawn from."""

    size: str
    features: tuple
    build: str
    seed: int
    index: int

    @property
    def name(self):
        """The song's file stem."""
        return f"{self.size}-{self.build}-{self.seed}-{self.index:04d}"

    def song(self):
        """The TypedSong."""
        return generated_song(
            self.size, self.features, self.seed, self.index, full=self.build == "full"
        )

    def pack(self):
        """(TypedSong, pygoattracker's pack.Packed)."""
        song = self.song()
        defines = FULL if self.build == "full" else tailored(song)
        return song, gtpack.pack(song, defines)


def specs(seed, count, size, mode, *, features=None, build="tailored"):
    """The songs of one run: `count` of `features` (fixed; default all), or `count` per
    sweep step."""
    sets = (
        sweep()
        if mode == "sweep"
        else [closure(FEATURES if features is None else features)]
    )
    return [
        Spec(size, fs, build, seed, k * count + j)
        for k, fs in enumerate(sets)
        for j in range(count)
    ]


def write(spec, out):
    """Write `spec`'s PSID and layout to directory `out`; its manifest record."""
    song, packed = spec.pack()
    (out / f"{spec.name}.sid").write_bytes(packed.sid(spec.name))
    lay = gtpack.layout(packed)
    (out / f"{spec.name}.json").write_text(json.dumps(lay, indent=1), "utf-8")
    return {
        "name": spec.name,
        "size": spec.size,
        "build": spec.build,
        "seed": spec.seed,
        "index": spec.index,
        "features": list(spec.features),
        "uses": list(uses(song)),
        "playroutine": hashlib.sha256(packed.playroutine()).hexdigest(),
    }


def generate(out, songs, mode):
    """Write `songs` (Specs) of `mode` to directory `out` with `manifest.json`; the
    manifest."""
    out.mkdir(parents=True, exist_ok=True)
    records = [write(s, out) for s in tqdm(songs, desc="generate", unit="song")]
    players = sorted({r["playroutine"] for r in records})
    made = {"mode": mode, "songs": records, "playroutines": players}
    if mode == "fixed" and len(players) != 1:
        raise AssertionError(f"fixed features made {len(players)} playroutines")
    (out / "manifest.json").write_text(json.dumps(made, indent=1), "utf-8")
    return made


def manifest(directory):
    """The manifest of the songs in `directory`."""
    return json.loads((directory / "manifest.json").read_text("utf-8"))


def _spec(record):
    """The Spec of manifest `record`."""
    keys = ("size", "features", "build", "seed", "index")
    return Spec(*(tuple(record[k]) if k == "features" else record[k] for k in keys))


def run_a(directory, jobs, calls=None):
    """Check A over the songs in `directory`, the facts of `calls` calls or of every call;
    findings to `directory/findings`."""
    songs, before = manifest(directory)["songs"], songchecks.load()
    results = songchecks.run(songchecks.check_a, songs, directory, jobs, calls)
    seeds = {s["name"]: s for s in songs}
    for name, recs in results.items():
        for r in recs:
            if r.get("equal") is False:
                found = {"song": seeds[name], "state": r["state"], "diff": r["diff"]}
                path = directory / "findings" / f"{name}.{r['state']}.json"
                songchecks.write_json(path, found)
    found = songchecks.summary_a(results, songs)
    return {
        "summary": found,
        "timing": songchecks.timing(results, songs),
        "load": [before, songchecks.load()],
        "songs": results,
    }


def run_b(directory, jobs, calls=None):
    """Check B over the songs in `directory`, per playroutine they share, the certified
    facts of `calls` calls or of every call."""
    songs, before, out = manifest(directory)["songs"], songchecks.load(), []
    for player in dict.fromkeys(s["playroutine"] for s in songs):
        group = [s for s in songs if s["playroutine"] == player]
        packed = _spec(group[0]).pack()[1]
        out.append(songchecks.check_b(directory, group, jobs, packed, calls))
    return {"variations": out, "load": [before, songchecks.load()]}


def run_certify(directories, jobs, calls=None):
    """The certify timing over the songs in `directories`, the facts of `calls` calls or of
    every call."""
    before, results, songs = songchecks.load(), {}, []
    for d in directories:
        mine = manifest(d)["songs"]
        results |= songchecks.run(songchecks.certify_only, mine, d, jobs, calls)
        songs += mine
    table = songchecks.timing(results, songs)
    return {"timing": table, "load": [before, songchecks.load()], "songs": results}


def _print_a(res):
    s = res["summary"]
    print(
        f"check A: {s['songs']} songs, {s['states']} states, {s['certified']} certified, "
        f"{s['equal']} equal, {len(s['unequal'])} unequal; forms {s['forms']}; "
        f"orbits {s['orbits']}; load {res['load']}"
    )
    for u in s["unequal"]:
        print(f"  UNEQUAL {u['song']} seed {u['seed']}")
    for u in s["not_certified"]:
        print(
            f"  not certified within {u['limit'][0]} calls / {u['limit'][1]} s: "
            f"{u['song']} state {u['state']} seed {u['seed']} ({u['form']})"
        )
    _print_certify(res)


def _print_b(res):
    for v in res["variations"]:
        n = v["instructions"]
        print(
            f"check B from {v['plain']} over {v['songs']} songs ({v['closed']} closed): "
            f"certified {n['certified']}, synthetic {n['synthetic']}, "
            f"union of songs {n['union']}; load {res['load']}"
        )
        for key in ("tools_only", "songs_only"):
            shown = " ".join(f"${a:04X}({name})" for a, name in v[key])
            print(f"  {key} {len(v[key])}: {shown}")


def _print_certify(res):
    print(f"certify, load {res['load']}")
    print("size states forms calls(median,max) seconds(median,max) limit(cpu s)")
    for cls, t in res["timing"].items():
        print(
            f"{cls:7} {t['states']:6}  {t['forms']}  {t['calls']}  {t['seconds']}  "
            f"{t['limit']}; {len(t['not_certified'])} not certified"
        )


CHECKS = {
    "check-a": ("check_a.json", run_a, _print_a),
    "check-b": ("check_b.json", run_b, _print_b),
}


def summary(directory):
    """Print the results saved in `directory`."""
    for name, printer in (
        ("check_a.json", _print_a),
        ("check_b.json", _print_b),
        ("certify.json", _print_certify),
    ):
        path = directory / name
        if path.exists():
            res = json.loads(path.read_text("utf-8"))
            songs = manifest(directory)["songs"]
            if name != "check_b.json":
                res["timing"] = songchecks.timing(res["songs"], songs)
            printer(res)


def smoke(out, jobs, calls=None):
    """Generate a few tiny songs of fixed features and a tiny full-build sweep into `out`
    and run checks A and B on them, the facts of `calls` calls or of every call."""
    fixed, full = out / "fixed", out / "sweep"
    generate(
        fixed,
        specs(0, 2, "tiny", "fixed", features=("gate", "pulsemod", "vibrato")),
        "fixed",
    )
    generate(full, specs(0, 1, "tiny", "sweep", build="full"), "sweep")
    res = {"check_a": run_a(fixed, jobs, calls), "check_b": run_b(full, jobs, calls)}
    songchecks.write_json(fixed / "check_a.json", res["check_a"])
    songchecks.write_json(full / "check_b.json", res["check_b"])
    return res


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    sub = ap.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="write songs, layouts and a manifest")
    gen.add_argument("dir", type=pathlib.Path)
    gen.add_argument("--seed", type=int, default=0)
    gen.add_argument("--count", type=int, default=1, help="songs, per step in a sweep")
    gen.add_argument("--size", choices=SIZES, nargs="+", default=["tiny"])
    gen.add_argument("--mode", choices=("fixed", "sweep"), default="fixed")
    gen.add_argument("--features", help="comma-separated, fixed mode; default all")
    gen.add_argument("--build", choices=("tailored", "full"), default="tailored")
    for name, helps in (
        ("check-a", "run facts against the plain orbit"),
        ("check-b", "forcing and walking back against the union of songs"),
        ("certify", "certify calls and seconds by size class"),
        ("smoke", "a few tiny songs through checks A and B"),
    ):
        p = sub.add_parser(name, help=helps)
        p.add_argument(
            "dir", type=pathlib.Path, nargs="+" if name == "certify" else None
        )
        p.add_argument("--jobs", type=int, default=len(os.sched_getaffinity(0)))
        p.add_argument(
            "--calls",
            type=int,
            help="the facts of this many calls (default every call)",
        )
    sub.add_parser("summary", help="print the saved results").add_argument(
        "dir", type=pathlib.Path
    )
    for p in sub.choices.values():
        p.add_argument("--json", type=pathlib.Path, help="also write the result here")
    return ap


def main(argv=None):
    """Command line entry."""
    args = _parser().parse_args(argv)
    os.environ.update(songchecks.THREADS)
    if args.command == "generate":
        features = None
        if args.features is not None:
            features = [f for f in args.features.split(",") if f]
        songs = [
            s
            for size in args.size
            for s in specs(
                args.seed,
                args.count,
                size,
                args.mode,
                features=features,
                build=args.build,
            )
        ]
        res = generate(args.dir, songs, args.mode)
        print(
            f"{len(songs)} songs in {args.dir}, {len(res['playroutines'])} playroutine(s)"
        )
    elif args.command == "summary":
        summary(args.dir)
        return 0
    elif args.command == "smoke":
        res = smoke(args.dir, args.jobs, args.calls)
        _print_a(res["check_a"])
        _print_b(res["check_b"])
    elif args.command == "certify":
        res = run_certify(args.dir, args.jobs, args.calls)
        songchecks.write_json(args.dir[0] / "certify.json", res)
        _print_certify(res)
    else:
        name, runner, printer = CHECKS[args.command]
        res = runner(args.dir, args.jobs, args.calls)
        songchecks.write_json(args.dir / name, res)
        printer(res)
    if args.json:
        songchecks.write_json(args.json, res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
