"""Discover lift opportunities across a family-balanced sample of HVSC playroutines."""

import argparse
from collections import Counter, defaultdict
import hashlib
from functools import partial
from itertools import islice
import json
import multiprocessing
from pathlib import Path
import random
import subprocess

from pebble import ProcessPool
from pysidtracker import sidid
from tqdm import tqdm

from sidlifter import (
    discovery,
    lifterstamp,
    lifttriage,
    memorysites,
    runscope,
    stages,
    transliterate,
    wpcorpus,
)


def catalog(root, matches, interrupts=False):
    """Group distinct eligible SIDs by primary SIDId match and variant profile."""
    files, omitted = {}, Counter()
    for path, names in tqdm(matches, desc="catalog", unit="sid"):
        data = path.read_bytes()
        header = wpcorpus.header(data)
        if not header or (header["kind"] == "RSID" and header["flags"] & 2):
            omitted["invalid" if not header else "basic"] += 1
            continue
        if not interrupts and not header["play"]:
            omitted["interrupt"] += 1
            continue
        key = hashlib.sha256(data).hexdigest()
        if key in files:
            omitted["duplicate"] += 1
            continue
        files[key] = {
            "path": str(path.relative_to(root)),
            "family": names[0] if names else sidid.UNIDENTIFIED,
            "variants": names[1:],
        }
    return {"files": files, "omitted": dict(omitted), "interrupts": interrupts}


def rounds(groups, rng):
    """One random item per nonempty group per round, without replacement."""
    active = sorted(groups)
    while active:
        rng.shuffle(active)
        for name in active:
            yield groups[name].pop()
        active = [name for name in active if groups[name]]


def sample(files, seed, fold=0, folds=1):
    """First maximize families, then profiles within each family. Folds hold out families."""
    rng = random.Random(seed)
    families = defaultdict(lambda: defaultdict(list))
    for key, row in sorted(files.items()):
        family = row["family"]
        if (
            int.from_bytes(hashlib.sha256(family.encode()).digest(), "big") % folds
            == fold
        ):
            families[family][tuple(row["variants"])].append(key)
    buckets = {}
    for family, profiles in families.items():
        for bucket in profiles.values():
            rng.shuffle(bucket)
        buckets[family] = list(rounds(profiles, rng))[::-1]
    return rounds(buckets, rng)


def write(root, dest, row, scope, *, snapshot=None):
    """Write the start song's translation, checking its content identity, and each other
    player's into its `transliterate.player_dir` of `dest`; the first's info, its scope the
    songs' of every player (none of a `snapshot`)."""
    data = (root / row["path"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != dest.name:
        raise ValueError("SID changed since catalog")
    dest.mkdir(parents=True, exist_ok=True)
    if snapshot:
        stages.snapshot(
            data, dest, scope=scope, tables=transliterate.tables_arg(snapshot)
        )
        return {}
    keep = {}
    made = transliterate.lifts(
        data, stages.HEADER, info_path=dest / stages.INFO, scope=scope, keep=keep
    )
    c, h, info = next(made)
    memorysites.save(dest / stages.C, keep.get("layout"))
    if "facts" in keep:
        summary = stages.portable_facts(
            keep["facts"], keep.get("synth"), keep["scope"], keep.get("bounds", {})
        )
        (dest / stages.FACTS).write_text(json.dumps(summary), encoding="utf-8")
    (dest / stages.C).write_text(c, encoding="utf-8")
    (dest / stages.HEADER).write_text(h, encoding="utf-8")
    for c, h, other in made:
        out = transliterate.player_dir(dest, list(other["headers"]), other["players"])
        (out / stages.C).write_text(c, encoding="utf-8")
        (out / stages.HEADER).write_text(h, encoding="utf-8")
        if info["scope"]["calls"]:
            info["scope"]["calls"] += other["scope"]["calls"]
    return info


def lift(root, dest, row, scope, metadata=None, *, snapshot=None):
    """:func:`write` the lift and scan it for construct evidence; `metadata` gets its info."""
    info = write(root, dest, row, scope, snapshot=snapshot)
    if metadata is not None:
        metadata.update(info)
    return list(discovery.scan(dest / stages.C))


def replay(out, report):
    """Rescan the successful translations of a saved run with the current metrics."""
    players = {
        k: v["family"] for k, v in report["selected"].items() if "failure" not in v
    }
    return discovery.group([out / k / stages.C for k in players], players)


def failure(result):
    """Keep compiler diagnostics and distinguish worker timeouts."""
    if isinstance(result, subprocess.CalledProcessError) and result.stderr:
        return (
            result.stderr.decode(errors="replace")
            if isinstance(result.stderr, bytes)
            else str(result.stderr)
        )
    if result is None:
        return "timeout"
    if isinstance(result, Exception):
        return repr(result)
    return None


def run(args, selected):
    """Keep each sampled failure in the denominator of the coverage report."""
    scope = runscope.asked(args, args.root)
    jobs = [(args.root, args.out / key, row, scope) for key, row in selected.items()]
    groups = defaultdict(list)

    def record(job, result):
        _, dest, row, _ = job
        if error := failure(result):
            row["failure"] = error
        else:
            for site in result:
                groups[site["kind"], site.pop("shape")].append(
                    dict(site, target=dest.name, path=str(dest / stages.C))
                )

    with ProcessPool(
        max_workers=args.jobs, context=multiprocessing.get_context("forkserver")
    ) as pool:
        wpcorpus.pool_map(
            pool,
            partial(lift, snapshot=args.stages),
            jobs,
            [args.timeout] * len(jobs),
            "lift",
            record,
        )
    return discovery.rank(
        groups,
        {key: row["family"] for key, row in selected.items() if "failure" not in row},
    )


def load_catalog(args):
    """Read an existing index or build one using the installed SIDId scanner."""
    if args.catalog.exists():
        index = json.loads(args.catalog.read_text(encoding="utf-8"))
        if index.get("interrupts", False) != args.interrupts:
            raise ValueError("use a separate catalog for interrupt players")
        return index
    if args.sidid:
        hits = json.loads(args.sidid.read_text(encoding="utf-8"))
        matches = ((Path(path), names) for path, names in sorted(hits.items()))
    else:
        paths = list(sidid.sid_paths([args.root]))
        matches = sidid.scan(paths, args.jobs, multi=True)
    index = catalog(args.root, matches, args.interrupts)
    args.catalog.parent.mkdir(parents=True, exist_ok=True)
    args.catalog.write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    return index


def paired(previous, report, rows):
    """Compare only successful lifts of matching content and scope."""
    old = json.loads((previous / "sample.json").read_text(encoding="utf-8"))
    if (
        any(old.get(k) != report.get(k) for k in ("scope", "calls", "limit"))
        or old["selected"].keys() != report["selected"].keys()
    ):
        raise ValueError("comparison requires identical sample and scope")
    a, b = (
        {key for key, row in run_info["selected"].items() if "failure" not in row}
        for run_info in (old, report)
    )
    common = a & b
    before = json.loads((previous / "discovery.json").read_text(encoding="utf-8"))
    return {
        "paired": len(common),
        "lost": sorted(a - b),
        "gained": sorted(b - a),
        "changes": discovery.compare(before, rows, common),
    }


def _parser():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, nargs="?")
    ap.add_argument("--rescan", action="store_true")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--catalog", type=Path)
    ap.add_argument("--against", type=Path)
    ap.add_argument("--sidid", type=Path)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--sample", type=int)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--fold", type=int, default=0)
    ap.add_argument("--folds", type=int, default=1)
    ap.add_argument(
        "--stages",
        nargs="?",
        const="detected",
        choices=("detected", "none"),
        help="retain full snapshots with selected table detection",
    )
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--interrupts", action="store_true")
    runscope.arguments(ap, hvsc=False)
    return ap


def main(argv=None):
    """Save a portable catalog, the exact sample, coverage and ranked sites."""
    ap = _parser()
    args = ap.parse_args(argv)
    if args.against and args.against.resolve() == args.out.resolve():
        ap.error("use separate run directories")
    if args.rescan:
        report = json.loads((args.out / "sample.json").read_text(encoding="utf-8"))
        _save(args, report, replay(args.out, report))
        return 0
    if args.root is None or not args.sample:
        ap.error("supply ROOT and --sample or --rescan")
    if (
        not 0 <= args.fold < args.folds
        or min(args.jobs, args.timeout, args.sample) <= 0
    ):
        ap.error("require 0 <= fold < folds and positive jobs, timeout and sample")
    if args.stages and args.interrupts:
        ap.error("full snapshots require play routines")
    if args.interrupts and not args.calls and args.scope != runscope.LENGTH:
        ap.error("interrupt players need --calls or --scope length")
    return _execute(args, ap)


def _execute(args, ap):
    args.out.mkdir(parents=True, exist_ok=True)
    args.root = args.root.resolve()
    args.catalog = args.catalog or args.out / "catalog.json"
    index = load_catalog(args)
    files = index["files"]
    ids = sample(files, args.seed, args.fold, args.folds)
    selected = {key: files[key] for key in islice(ids, args.sample)}
    if not selected:
        ap.error("no eligible files")
    report = {
        "seed": args.seed,
        "stages": args.stages,
        "timeout": args.timeout,
        "fold": args.fold,
        "folds": args.folds,
        "eligible": len(files),
        "omitted": index["omitted"],
        "selected": selected,
        "lifter": lifterstamp.identity(),
        "scope": args.scope,
        "calls": args.calls,
        "limit": args.limit,
    }
    manifest = args.out / "sample.json"
    manifest.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(
        len(files),
        "eligible",
        len(selected),
        "selected",
        len({r["family"] for r in selected.values()}),
        "groups",
        flush=True,
    )
    if args.plan:
        return 0
    rows = run(args, selected)
    good = [r for r in selected.values() if "failure" not in r]
    report["lifted"] = len(good)
    report["represented"] = dict(Counter(r["family"] for r in good))
    manifest.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    _save(args, report, rows)
    print(
        len(good), "lifted", len(report["represented"]), "groups", len(rows), "shapes"
    )
    return 0 if good else 1


def _save(args, report, rows):
    lifttriage.save(rows, args.out / "discovery.json")
    if args.against:
        delta = paired(args.against, report, rows)
        (args.out / "delta.json").write_text(
            json.dumps(delta, indent=1) + "\n", encoding="utf-8"
        )
        print(delta["paired"], "paired", len(delta["changes"]), "shape changes")


if __name__ == "__main__":
    raise SystemExit(main())
