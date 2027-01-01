"""Lift and replay a player-balanced HVSC sample with two lifter stacks, tune by tune.

``python -m sidlifter.hvsc_pair HVSC --catalog all.json --out DIR --stack A= --stack B=DIR[:DIR]
--tunes N``: a stack is the directories its workers import from first (packages, GI tools),
none for the installed ones. Each tune is lifted by both stacks one after the other in the same
slot, under one wall-clock limit, then each lift is replayed against the original's SID writes
under its own. Results are kept by the digest of what a stack imports, so a changed stack
starts afresh and an interrupted run goes on. See docs/corpus.md.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FutureTimeout
import hashlib
import importlib
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

from pebble import ProcessPool
from tqdm import tqdm

import sidlifter

#: Kept lifts by content or version: a stack under test must not be given another's.
CACHES = ("GI_LIFT_CACHE", "GI_FOOTPRINT_CACHE")
#: Outcomes from best to worst; a pair got worse where B's comes after A's.
RANK = (
    "exact",
    "overrun rule changes the original",
    "trap",
    "no build",
    "refused: stack page",
    "refused",
    "lift error",
    "replay error",
    "wrong writes",
)
#: Outcomes that tell nothing of the lift: a limit was reached.
LIMITS = ("lift timeout", "replay timeout")
#: The play calls a second the shortest screening that covers a replay assumes.
FRAMES = 50
#: What the stages of a tune lifted again alone are kept under, beside their first rows.
ALONE = " alone"
#: Lifts a worker makes before another replaces it, which bounds its memory.
LIFTS = 50


def _use(paths, warm):
    """Make a worker one of the stack at `paths`, its modules loaded."""
    sys.path[:0] = paths
    overlays = (Path(p, "sidlifter") for p in paths)
    sidlifter.__path__[:0] = [str(p) for p in overlays if p.is_dir()]
    stage = importlib.import_module("sidlifter.hvsc_pairstage")
    if warm:
        dest = Path(warm["dest"], str(os.getpid()), warm["tune"])
        stage.warm({**warm, "dest": dest})


def _run(stage, item):
    return getattr(importlib.import_module("sidlifter.hvsc_pairstage"), stage)(item)


class Stack:
    """One stack's workers, `name` and the `key` its results are kept by."""

    def __init__(self, spec, jobs, warm):
        self.name, _, paths = spec.partition("=")
        paths = [str(Path(p).resolve(strict=True)) for p in paths.split(":") if p]
        here = str(Path(__file__).resolve().parents[1])
        self.pool = ProcessPool(
            max_workers=jobs,
            max_tasks=LIFTS,
            context=multiprocessing.get_context("forkserver"),
            initializer=_use,
            initargs=([*paths, here], warm),
        )
        digest, self.identity = self.ask("identity", None, None)
        self.key = f"{self.name}-{digest[:16]}"

    def ask(self, stage, item, limit):
        """The stage's result in a worker, stopped after `limit` seconds of its own."""
        return self.pool.schedule(_run, args=(stage, item), timeout=limit).result()

    def bounded(self, stage, item, limit):
        """:meth:`ask`, a limit reached or a lost worker as an outcome."""
        try:
            return self.ask(stage, item, limit)
        except FutureTimeout:
            return {"outcome": f"{stage} timeout", "seconds": limit}
        except Exception as error:  # pylint: disable=broad-exception-caught
            return {"outcome": "error", "type": type(error).__name__, "detail": ""}

    def stop(self):
        """End the workers."""
        self.pool.stop()
        self.pool.join()


class Results:
    """A committed JSON row per (stack, stage, tune)."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute(
            "create table if not exists rows (stack, stage, tune, row, "
            "primary key (stack, stage, tune))"
        )

    def put(self, rows):
        """Commit ``(stack, stage, tune, row)`` rows together."""
        with self.db:
            self.db.executemany(
                "insert or replace into rows values (?, ?, ?, ?)",
                [(*k, json.dumps(row)) for *k, row in rows],
            )

    def get(self, stack, stage):
        """``{tune: row}`` of a stage of a stack."""
        got = self.db.execute(
            "select tune, row from rows where stack = ? and stage = ?", (stack, stage)
        )
        return {tune: json.loads(row) for tune, row in got}


def stream(work, items, jobs, desc):
    """``(item, result)`` of `work` on each of `items` as they finish, `jobs` at a time."""
    meter = tqdm(
        total=len(items), desc=desc, unit="tune", smoothing=0.02, disable=False
    )
    items = iter(items)
    with meter, ThreadPoolExecutor(jobs) as threads:
        running = {}
        while True:
            for item in items:
                running[threads.submit(work, item)] = item
                if len(running) == jobs:
                    break
            if not running:
                return
            for done in wait(running, return_when=FIRST_COMPLETED).done:
                meter.update()
                yield running.pop(done), done.result()


def screen(args, stack, results, wanted):
    """``(tunes, set aside)``, each ``{digest: catalog row}``: the first `wanted` of the seeded
    order whose original loads no device, and those passed over for them."""
    known = results.get(stack.key, "loads")
    seconds = args.seconds or args.calls / FRAMES

    def look(entry):
        item = {"root": args.root, "row": entry[1], "seconds": seconds}
        return stack.bounded("loads", item, args.replay_timeout)

    kept, aside, start = {}, {}, 0
    while len(kept) < wanted:
        stop = start + max(wanted - len(kept), args.jobs)
        ask = {"catalog": args.catalog, "seed": args.seed, "start": start, "stop": stop}
        batch = stack.ask("order", ask, None)
        todo = [e for e in batch if e[0] not in known]
        for (tune, _), row in stream(look, todo, args.jobs, "loads"):
            known[tune] = row
            results.put([(stack.key, "loads", tune, row)])
        for tune, row in batch:
            if len(kept) < wanted:
                (aside if known[tune].get("aside") else kept)[tune] = row
        if len(batch) < stop - start:
            break
        start = stop
    return kept, {k: {**row, **known[k]} for k, row in aside.items()}


def _keep(work, dest):
    """Copy the C and headers of the lift in `work` to `dest`, in place of any there."""
    shutil.rmtree(dest, ignore_errors=True)
    for path in work.rglob("*.[ch]"):
        to = dest / path.relative_to(work)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, to)


def pair(args, stacks, entry, limit=None):
    """The `stacks`' rows of one tune: its lifts one after the other, the stack that goes first
    by the tune, then their replays, in a temporary directory: OUT may be on a network.
    """
    with tempfile.TemporaryDirectory(
        prefix="pair-", ignore_cleanup_errors=True
    ) as work:
        return _paired(args, stacks, entry, limit, Path(work))


def _paired(args, stacks, entry, limit, work):
    """:func:`pair` in the directory `work`."""
    tune, row = entry
    turn = stacks[:: -1 if int(tune[:8], 16) & 1 else 1]
    base = {"root": args.root, "row": row, "limit": args.seconds, "calls": args.calls}
    items = {s: {**base, "dest": str(work / s.name / tune)} for s in turn}
    rows = []
    for stack in turn:
        got = stack.bounded("lift", items[stack], limit or args.timeout)
        items[stack]["lift"] = got
        rows.append((stack.key, "lift", tune, got))
    for stack in turn:
        if items[stack]["lift"]["outcome"] == "lifted":
            got = stack.bounded("replay", items[stack], args.replay_timeout)
            rows.append((stack.key, "replay", tune, got))
        if stack.name in args.keep:
            _keep(work / stack.name / tune, Path(args.out, "lifts", stack.key, tune))
    return rows


def outcome(lift, replay):
    """``(outcome, detail)`` of one stack's `lift` and `replay` rows of a tune."""
    if lift["outcome"] != "lifted":
        kind, detail = lift["outcome"], lift.get("type", "")
        if kind == "refused" and "stack page" in lift["detail"]:
            kind = "refused: stack page"
        kind = "lift error" if kind == "error" else kind
        return kind, " ".join(filter(None, [detail, *map(lift.get, ("detail", "at"))]))
    got = replay["outcome"]
    songs = replay.get("songs", [])
    first = next((s for s in songs if s["outcome"] != "ok"), replay)
    where = [
        f"{k} {first[k]}" for k in ("song", "call", "at", "want", "got") if k in first
    ]
    detail = " ".join([got, *where, first.get("detail", "")]).strip()
    kinds = {
        "ok": "exact",
        "writes differ": "wrong writes",
        "jam": "trap",
        "cycles": "trap",
        "error": "replay error",
    }
    if got.startswith("trap"):
        return "trap", detail
    if got.startswith(("compile", "link")):
        return "no build", detail
    if got.startswith("run:"):
        return "wrong writes", detail
    return kinds.get(got, got), detail


def judged(results, stack, tunes):
    """``{tune: (outcome, detail, C bytes, lift seconds)}`` of a stack, a lone rerun in place
    of its row: the bytes None of a tune not lifted, the seconds None of one lifted alone.
    """
    lifts, replays = results.get(stack, "lift"), results.get(stack, "replay")
    again = results.get(stack, "lift" + ALONE)
    lifts |= {t: {**row, "seconds": None} for t, row in again.items()}
    replays |= results.get(stack, "replay" + ALONE)
    return {
        t: (*outcome(row, replays.get(t)), row.get("bytes"), row["seconds"])
        for t in tunes
        if (row := lifts.get(t))
    }


def report(tunes, a, b):
    """The paired outcomes of `a` and `b` (:func:`judged`): the table, every pair that got
    worse or better, those a limit hid and the C bytes and lift seconds of the tunes both lifted.
    """
    both = [t for t in tunes if t in a and t in b]
    table = Counter((a[t][0], b[t][0]) for t in both)
    rank = {name: i for i, name in enumerate(RANK)}
    groups = defaultdict(list)
    for t in both:
        (x, why_a, *_), (y, why_b, *_) = a[t], b[t]
        row = {**tunes[t], "tune": t, "a": x, "b": y, "why_a": why_a, "why_b": why_b}
        if x in LIMITS or y in LIMITS:
            if x != y:
                groups["limited"].append(row)
        elif y == "refused: stack page" and x != y:
            groups["stack page"].append(row)
        elif rank[x] != rank[y]:
            groups["worse" if rank[y] > rank[x] else "better"].append(row)
        elif why_a != why_b:
            groups["changed"].append(row)
    lifted = [t for t in both if a[t][2] and b[t][2]]
    timed = [t for t in lifted if a[t][3] and b[t][3]]
    ratios = sorted(b[t][3] / a[t][3] for t in timed)
    return {
        "tunes": len(both),
        "table": [[*k, n] for k, n in table.most_common()],
        **{
            k: groups[k]
            for k in ("worse", "stack page", "limited", "changed", "better")
        },
        "lifted": {
            "tunes": len(lifted),
            "bytes": [sum(x[t][2] for t in lifted) for x in (a, b)],
            "seconds": [round(sum(x[t][3] for t in timed), 2) for x in (a, b)],
            "timed": len(timed),
            "median ratio": ratios and round(ratios[len(ratios) // 2], 3),
            "each": {tunes[t]["path"]: [*a[t][2:], *b[t][2:]] for t in lifted},
        },
    }


def show(got):
    """Print the paired table, the pairs that got worse and the sizes."""
    for x, y, n in got["table"]:
        print(f"{n:6d}  {x} -> {y}")
    for name in ("worse", "stack page", "limited"):
        print(f"{name}: {len(got[name])}")
        for row in got[name]:
            print(f"  {row['path']} [{row['family']}]: {row['a']} -> {row['b']}")
            print(f"    A {row['why_a']}\n    B {row['why_b']}")
    lifted = got["lifted"]
    print("set aside:", len(got["aside"]))
    print("of", lifted["tunes"], "tunes both lifted, A then B:")
    print("  C bytes", *lifted["bytes"])
    print(
        "  lift seconds of",
        lifted["timed"],
        "not lifted alone:",
        *lifted["seconds"],
        "median ratio",
        lifted["median ratio"],
    )


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", type=Path, help="HVSC C64Music")
    ap.add_argument("--catalog", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--stack",
        action="append",
        required=True,
        metavar="NAME=[DIR[:DIR]]",
        help="the release then the candidate, or the release alone to lift it ahead",
    )
    ap.add_argument("--tunes", type=int, required=True, help="the sample's size")
    ap.add_argument(
        "--also", nargs="*", default=[], help="paths taken beside the sample"
    )
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument(
        "--seconds", type=float, help="the play each song is held to at most"
    )
    ap.add_argument("--timeout", type=float, default=10, help="seconds per lift")
    ap.add_argument("--rerun", type=float, default=60, help="seconds per lone rerun")
    ap.add_argument("--rerun-jobs", type=int, default=1, help="reruns at a time")
    ap.add_argument(
        "--replay-timeout", type=float, default=300, help="seconds per replay"
    )
    ap.add_argument(
        "--calls", type=int, default=1500, help="play calls of a song at most"
    )
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--keep", nargs="*", default=[], help="stacks whose C is kept")
    return ap


def alone(args, stacks, results, tunes, named=()):
    """Lift again with the longer limit, on the stack that did, the tunes one stack alone
    timed out and any `named` one, `rerun_jobs` at a time."""
    first, other = [results.get(s.key, "lift") for s in stacks]
    work = []
    for stack, rows, others in zip(stacks, (first, other), (other, first)):
        done = results.get(stack.key, "lift" + ALONE)
        work += [
            (stack, (t, row))
            for t, row in tunes.items()
            if rows[t]["outcome"] == "lift timeout"
            and (t in named or others[t]["outcome"] != "lift timeout")
            and t not in done
        ]

    def again(item):
        return pair(args, item[:1], item[1], args.rerun)

    for _, rows in stream(again, work, args.rerun_jobs, "alone"):
        results.put([(key, stage + ALONE, *rest) for key, stage, *rest in rows])


def settle(path, config):
    """Write `config` to `path`, or refuse a run of another."""
    if path.exists() and json.loads(path.read_text(encoding="utf-8")) != config:
        raise SystemExit("another sample or limits, use a separate output directory")
    path.write_text(json.dumps(config, indent=1) + "\n", encoding="utf-8")


def sweep(args, stacks, results, named):
    """The report of the sample of `args` and the `named` tunes, each stack lifting the tunes
    it lacks a row of; None of a single stack, whose rows a later pair is judged against.
    """
    kept, aside = screen(args, stacks[0], results, args.tunes)
    tunes = named | kept
    done = {s: results.get(s.key, "lift") for s in stacks}
    lacks = {t: [s for s in stacks if t not in done[s]] for t in tunes}
    work = [e for e in tunes.items() if lacks[e[0]]]

    def lifted(entry):
        return pair(args, lacks[entry[0]], entry)

    for _, rows in stream(lifted, work, args.jobs, "pairs"):
        results.put(rows)
    if len(stacks) == 1:
        return None
    alone(args, stacks, results, tunes, named)
    return {
        "stacks": {s.key: s.identity.splitlines() for s in stacks},
        "aside": aside,
        **report(tunes, *(judged(results, s.key, tunes) for s in stacks)),
    }


def main(argv=None):
    """Run or resume the sweep and write OUT/report.json; exit 1 where a pair got worse."""
    ap = _parser()
    args = ap.parse_args(argv)
    if len(args.stack) > 2:
        ap.error("give one or two stacks")
    for name in CACHES:
        os.environ.pop(name, None)
    os.environ["TQDM_DISABLE"] = "1"
    args.root, args.out = str(args.root.resolve()), args.out.resolve()
    args.catalog = str(args.catalog.resolve())
    args.out.mkdir(parents=True, exist_ok=True)
    files = json.loads(Path(args.catalog).read_text(encoding="utf-8"))["files"]
    named = {k: v for k, v in files.items() if v["path"] in args.also}
    if len(named) != len(set(args.also)):
        ap.error("a path of --also is not in the catalog")
    head = hashlib.sha256(Path(args.catalog).read_bytes()).hexdigest()
    limits = ("seed", "seconds", "timeout", "rerun", "replay_timeout", "calls")
    config = {"catalog": head, **{k: getattr(args, k) for k in limits}}
    settle(args.out / "config.json", config)
    results = Results(args.out / "results.sqlite")
    tune, row = next(iter(files.items()))
    warm = {"root": args.root, "tune": tune, "row": row, "limit": 1}
    stacks = []
    with tempfile.TemporaryDirectory(
        prefix="warm-", ignore_cleanup_errors=True
    ) as work:
        try:
            for spec in args.stack:
                stacks.append(Stack(spec, args.jobs, {**warm, "dest": work}))
            got = sweep(args, stacks, results, named)
        finally:
            for stack in stacks:
                stack.stop()
    if got is None:
        return 0
    path = args.out / "report.json"
    path.write_text(json.dumps(got, indent=1) + "\n", encoding="utf-8")
    show(got)
    return int(bool(got["worse"]))


if __name__ == "__main__":
    raise SystemExit(main())
