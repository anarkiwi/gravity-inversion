"""Checkpoint distinct HVSC lifts until the requested number pass C discovery."""

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager, redirect_stderr
import hashlib
from itertools import islice
import json
import multiprocessing
from pathlib import Path
import sys
import threading
import time
import traceback

from pebble import ProcessPool
from tqdm import tqdm

import discovery
import hvsc_discovery as survey
import lifterstamp
import lifttriage
import runscope
import stages
import wpcorpus

#: The stack samples of one lift, the frames each keeps, and the module idle threads wait in.
STACKS = "stacks.jsonl"
DEPTH = 12
WAIT = threading.__file__


def _save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def _innermost():
    """The innermost frames of the thread at work: the others wait in `threading`."""
    for (
        ident,
        frame,
    ) in sys._current_frames().items():  # pylint: disable=protected-access
        if ident == threading.get_ident() or frame.f_code.co_filename == WAIT:
            continue
        found = []
        while frame and len(found) < DEPTH:
            code = frame.f_code
            found.append((code.co_filename, frame.f_lineno, code.co_name))
            frame = frame.f_back
        return found
    return []


@contextmanager
def _sampled(path, interval=1.0):
    """Append ``[elapsed, frames]`` to `path` every `interval` seconds, holding the GIL:
    a gap is a native call that keeps it."""
    done = threading.Event()

    def sample():
        start = time.monotonic()
        with path.open("w", encoding="utf-8", buffering=1) as log:
            while not done.wait(interval):
                if frames := _innermost():
                    row = [round(time.monotonic() - start, 1), frames]
                    log.write(json.dumps(row) + "\n")

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def stuck(path):
    """``(stage, source, elapsed)`` of a killed lift's last stack sample, None without."""
    if not path.is_file():
        return None
    lines = [n for n in path.read_text(encoding="utf-8").split("\n")[:-1] if n]
    if not lines:
        return None
    elapsed, ((name, line, function), *_) = json.loads(lines[-1])
    return f"{Path(name).name}.{function}", f"{name}:{line}", elapsed


def measure(root, dest, row, scope):
    """Persist the individual reports and return compact progress metadata."""
    start = time.monotonic()
    dest.mkdir(parents=True, exist_ok=True)
    with _sampled(dest / STACKS):
        result = _measure(root, dest, row, scope)
    return dict(result, seconds=round(time.monotonic() - start, 2))


def _measure(root, dest, row, scope):
    try:
        groups = defaultdict(list)
        with (dest / "lift.log").open("w", encoding="utf-8") as log, redirect_stderr(
            log
        ):
            info = {}
            sites = survey.lift(root, dest, row, scope, info)
        for site in sites:
            groups[site["kind"], site.pop("shape")].append(
                dict(site, target=dest.name, path=str(dest / stages.C))
            )
        rows = discovery.rank(groups)
        lifttriage.save(rows, dest / "discovery.json")
        pairs = [s for s in sites if s.get("pitch")]
        return {
            "sites": len(sites),
            "pitch": len(pairs),
            "resolved_lanes": sum(bool(pcs) for s in pairs for pcs in s["load_pcs"]),
            "interrupt": "cycles" in info,
            "scope": info.get("scope"),
            "unbounded": len(info.get("unbounded", ())),
            "traps": len(info.get("traps", ())),
        }

    except Exception as exc:  # pylint: disable=broad-exception-caught
        with (dest / "lift.log").open("a", encoding="utf-8") as log:
            traceback.print_exc(file=log)
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        return {
            "failure": survey.failure(exc),
            "stage": f"{Path(frame.filename).name}.{frame.name}",
            "source": f"{frame.filename}:{frame.lineno}",
            "error": type(exc).__name__,
        }


def _record(job, result):
    _, dest, row, _ = job
    if not isinstance(result, dict):
        stage, source, sampled = stuck(dest / STACKS) or ("worker", None, None)
        result = {
            "failure": survey.failure(result),
            "stage": stage,
            "source": source,
            "sampled": sampled,
            "error": "timeout" if result is None else type(result).__name__,
        }
    dest.mkdir(parents=True, exist_ok=True)
    _save(dest / "status.json", result)
    row.update(result)


def _run(args, files, keys):
    scope = runscope.Asked(args.scope, args.calls, args.root)
    selected = {}
    remaining = args.minimum
    with ProcessPool(
        max_workers=args.jobs, context=multiprocessing.get_context("forkserver")
    ) as pool:
        while remaining > 0:
            batch = list(islice(keys, max(args.jobs, remaining)))
            if not batch:
                break
            jobs = []
            for key in batch:
                row = selected[key] = dict(files[key])
                dest = args.out / key
                marker = dest / "status.json"
                if marker.exists():
                    row.update(json.loads(marker.read_text(encoding="utf-8")))
                else:
                    jobs.append((args.root, dest, row, scope))
            if jobs:
                wpcorpus.pool_map(
                    pool,
                    measure,
                    jobs,
                    [args.timeout] * len(jobs),
                    "discover",
                    _record,
                )
            remaining -= sum("failure" not in selected[key] for key in batch)
            print(
                len(selected),
                "attempts,",
                args.minimum - remaining,
                "lifts,",
                max(0, remaining),
                "needed",
                flush=True,
            )
    return selected


def summarize(out, selected):
    """Aggregate one vote per represented player, retaining site counts and drill-downs."""
    population = Counter(v["family"] for v in selected.values() if "failure" not in v)
    groups = defaultdict(Counter)
    failures = Counter()
    examples = {}
    for key, row in tqdm(selected.items(), desc="triage", unit="tune"):
        if "failure" in row:
            cause = row["stage"], row["error"]
            failures[cause] += 1
            examples.setdefault(cause, key)
            continue
        path = out / key / "discovery.triage.json"
        for item in json.loads(path.read_text(encoding="utf-8")):
            cause = item["metric"], item["reason"]
            groups[cause][row["family"]] += 1
            if cause not in examples:
                examples[cause] = {
                    "example": key,
                    "inspect": item["inspect"],
                    "command": item["command"],
                    "sites": 0,
                }
            examples[cause]["sites"] += item["count"]
    findings = [
        {
            "metric": metric,
            "reason": reason,
            "targets": sum(counts.values()),
            "players": len(counts),
            "breadth": sum(
                count / population[family] for family, count in counts.items()
            ),
            **examples[metric, reason],
        }
        for (metric, reason), counts in groups.items()
    ]
    _save(
        out / "triage.json",
        sorted(findings, key=lambda r: (-r["breadth"], -r["sites"])),
    )
    _save(
        out / "failures.json",
        [
            {
                "stage": stage,
                "error": error,
                "targets": count,
                "example": examples[stage, error],
            }
            for (stage, error), count in failures.most_common()
        ],
    )
    return population


def main(argv=None):
    """Resume only when sample order, scope and installed lifter agree."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--catalog", required=True, type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--minimum", type=int, required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--seed", type=int, default=1)
    runscope.arguments(ap, hvsc=False)
    args = ap.parse_args(argv)
    index = json.loads(args.catalog.read_text(encoding="utf-8"))
    if min(args.minimum, args.jobs, args.timeout) <= 0:
        ap.error("minimum, jobs and timeout must be positive")
    if index["interrupts"] and args.scope != runscope.LENGTH and not args.calls:
        ap.error("interrupt players require --scope length or --calls")
    args.root = args.root.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    config = {
        "seed": args.seed,
        "catalog": hashlib.sha256(args.catalog.read_bytes()).hexdigest(),
        "lifter": lifterstamp.identity(),
        "scope": args.scope,
        "calls": list(args.calls) if isinstance(args.calls, tuple) else args.calls,
        "timeout": args.timeout,
    }
    stamp = args.out / "config.json"
    if stamp.exists() and json.loads(stamp.read_text(encoding="utf-8")) != config:
        ap.error("incompatible checkpoint, use a separate output directory")
    _save(stamp, config)
    files = index["files"]
    selected = _run(args, files, survey.sample(files, args.seed, 0, 1))
    represented = summarize(args.out, selected)
    lifted = sum(represented.values())
    _save(
        args.out / "sample.json",
        dict(
            config,
            selected=selected,
            represented=represented,
            eligible=len(files),
            omitted=index["omitted"],
            lifted=lifted,
        ),
    )
    print(lifted, "successful,", len(represented), "players")
    return int(lifted < args.minimum)


if __name__ == "__main__":
    raise SystemExit(main())
