"""Recover frozen lift cohorts and compare C readability and compiler outputs."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache, partial
import hashlib
import json
from pathlib import Path
import resource
import string
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback

from tqdm import tqdm
from c_clearly.census import COGNITIVE, census

from sidlifter import csyntax
from sidlifter.recovery import c64run, irqrun
from sidlifter.recovery.indirect import functions
from sidlifter.recovery.objects import C64, object_bytes
from sidlifter.recovery.pipeline import recover
from sidlifter.recovery.traversal import field, text

TOOLS = Path(__file__).resolve().parent
COSTS = ("complexity", "locals", "lines", "statements")
SHOWN = ("opacity", "opaque-name", "raw-memory", "raw-hardware", *COSTS)
ARMS = ("before", "baseline", "after")
RESIDUAL = ("opaque-name", "raw-memory")
TIMEOUT = 900
CALLS = 3000
VALID = ("identical", "replayed")
HARNESS = (
    TOOLS / "benchmark.py",
    TOOLS / "c64run.py",
    TOOLS / "irqrun.py",
    TOOLS / "objects.py",
    TOOLS.parent / "csyntax.py",
    TOOLS.parent / "sidtrace.py",
    C64 / "driver.c",
    C64 / "driver.h",
)


@lru_cache
def sources(files):
    """Digest of the source files a stored result depends on."""
    digest = hashlib.sha256()
    for path in files or sorted(TOOLS.glob("*.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def fingerprint(*options, files=None):
    """Identify the sources and options a stored result depends on."""
    return hashlib.sha256((sources(files) + repr(options)).encode()).hexdigest()


def pattern(name):
    """Replace numeric and address tags so generated names group by shape."""

    def shape(token):
        if csyntax.HEX.issuperset(token) and not token[1:2].isdecimal():
            return "N"
        out = ""
        while token:
            digit = token[0].isdecimal()
            out += "N" if digit else token[0]
            token = token.lstrip(string.hexdigits) if digit else token[1:]
        return out

    return "_".join(map(shape, name.split("_")))


def _reason(message):
    """A rejection's reason without the number of the call it names."""
    first, *rest = message.split("call ")
    return first + "".join(
        "call " + ("N" + r.lstrip(string.digits) if r[:1].isdecimal() else r)
        for r in rest
    )


def kinds(source, header, names):
    """Count the declarations behind each identifier by kind."""
    funcs = {fn.name: fn for fn in functions(source)}
    macros = csyntax.macros(header, source).keys()
    found = {name: Counter() for name in names}
    for fn in funcs.values():
        labels = {text(field(n, "label")) for n in fn.nodes["labeled_statement"]}
        for name in names:
            if name in fn.params:
                found[name]["parameter"] += 1
            elif name in fn.bindings:
                found[name]["local"] += 1
            elif name in labels:
                found[name]["label"] += 1
    for name, count in found.items():
        if not count:
            count[
                (
                    "function"
                    if name in funcs
                    else "macro" if name in macros else "file-scope"
                )
            ] += 1
    return found


def measure(path):
    """Count function-level sites, per-function costs and unnamed storage."""
    report = census(path, [path.parent, C64])
    counts = Counter({key: sum(getattr(report, key).values()) for key in COSTS})
    sites = [s for s in report.sites if s.function and s.cls != COGNITIVE]
    counts.update(site.cls for site in sites)
    counts["opacity"] = counts["opaque-name"] + 2 * counts["raw-memory"]
    names = {s.detail for s in sites if s.cls == "opaque-name"}
    header = path.with_name(path.stem.removesuffix("_play") + ".h")
    declared = kinds(
        path.read_text(encoding="utf8"),
        header.read_text(encoding="utf8") if header.exists() else "",
        names,
    )
    residual = {
        "opaque-name": {name: dict(declared[name]) for name in sorted(names)},
        "raw-memory": Counter(
            s.detail.split()[0] for s in sites if s.cls == "raw-memory"
        ),
    }
    return counts, residual


def metrics(path):
    """Count function-level sites and total per-function costs."""
    return measure(path)[0]


def built(path, target):
    """Return an object, or None when the compiler rejects the source."""
    try:
        return object_bytes(path, target)
    except subprocess.CalledProcessError:
        return None


def runner(path, calls, sid):
    """The run that judges a lift: its SID's timed machine, else a linked C64 program."""
    if sid:
        return partial(irqrun.measure, sid=sid, cycles=irqrun.scope(path))
    return partial(c64run.measure, calls=calls)


def original(path, mos, scope, caches):
    """Measure the input once: its census and its run under jennings."""
    mark = fingerprint(mos, *map(str, scope), files=HARNESS)
    for cache in caches:
        row = stored(cache, mark)
        if row:
            return row
    row = {"fingerprint": mark, "host": built(path, False) is not None}
    if row["host"]:
        row["before"], row["residual"] = measure(path)
    if mos:
        with TemporaryDirectory() as directory:
            row["c64"] = c64run.summary(runner(path, *scope)(path, directory))
        info = path.with_name("info.json")
        if "trap" in row["c64"] and info.exists():
            listed = json.loads(info.read_bytes()).get("traps", {})
            kind = listed.get(str(row["c64"]["trap"]), ["unlisted"])[0]
            row["c64"]["cause"] += f" ({kind})"
    caches[0].parent.mkdir(parents=True, exist_ok=True)
    caches[0].write_text(json.dumps(row), encoding="utf8")
    return row


class Validator:
    """Accept a candidate pair by identical objects, else by its run."""

    def __init__(self, path, mos, scope):
        self.lift = path, mos, runner(path, *scope)
        self.host = built(path, False)
        self.accepted = built(path, True) if mos else None
        self.arm, self.reading, self.reasons = None, None, []

    def original(self):
        """Run the input once more, keeping its writes for comparison."""
        if self.arm is None:
            with TemporaryDirectory() as directory:
                self.arm = self.lift[2](self.lift[0], directory)
        return self.arm

    def __call__(self, source, header):
        path, mos, measured = self.lift
        with TemporaryDirectory() as directory:
            candidate = Path(directory) / path.name
            candidate.write_text(source, encoding="utf8")
            candidate.with_suffix(".h").write_text(header, encoding="utf8")
            if not mos:
                return built(candidate, False) == self.host
            made = built(candidate, True)
            if made == self.accepted:
                return True
            first = self.original()
            reasons = ["original " + first["cause"]] if "stage" in first else None
            if reasons is None:
                arm = measured(candidate, directory)
                reasons = c64run.judge(first, arm)
            self.reasons.extend(reasons)
            if reasons:
                return False
            self.accepted, self.reading = made, c64run.summary(arm)
            return True


def compare(path, output, mos=True, scope=(CALLS, None), caches=()):
    """Recover one lift, keeping each stage whose result is validated."""
    caches = [output.with_name("original.json"), *caches]
    row = {"original": original(path, mos, scope, caches)}
    if "before" not in row["original"]:
        return row
    before = row["original"]["before"]
    accept = Validator(path, mos, scope)
    source, header, stats = recover(path, verify_views=mos, accept=accept)
    output.write_text(source, encoding="utf8")
    output.with_suffix(".h").write_text(header, encoding="utf8")
    changed = any(
        path.with_suffix(s).read_bytes() != output.with_suffix(s).read_bytes()
        for s in (".c", ".h")
    )
    after, residual = measure(output) if changed else (before, None)
    row.update(
        stats=stats,
        mode=stats["mode"],
        changed=changed,
        after=after,
        residual=residual or row["original"]["residual"],
        host=accept.host == built(output, False),
        identical=accept.reading is None,
        rejected=stats["rejected"],
        reasons=accept.reasons,
    )
    if accept.reading:
        row["reading"] = accept.reading
    return row


def tier(row):
    """How a lift's reading copy was validated, or why it was not."""
    if "before" not in row["original"]:
        return "uncompilable"
    if "crash" in row:
        return "crashed"
    if "c64" not in row["original"]:
        return "identical"
    if "stage" in row["original"]["c64"]:
        return "unrunnable"
    return "identical" if row["identical"] else "replayed"


def crash_site(error):
    """Name the innermost recovery frame an exception passed through."""
    frames = traceback.extract_tb(error.__traceback__)
    frame = next(
        (f for f in reversed(frames) if Path(f.filename).parent == TOOLS), frames[-1]
    )
    return f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"


def one(path, output, mos, scope, caches):
    """Write one lift's result, recording any exception by type and site."""
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        row = compare(path, output, mos, scope, caches)
    except Exception as error:  # pylint: disable=broad-exception-caught
        cache = stored(output.with_name("original.json"), None)
        row = {
            "original": cache or {},
            "crash": {
                "type": type(error).__name__,
                "site": crash_site(error),
                "message": str(error)[:500],
            },
        }
    output.with_name("result.json").write_text(
        json.dumps({"fingerprint": fingerprint(mos, *map(str, scope)), **row}),
        encoding="utf8",
    )


def isolated(path, output, options):
    """Run one lift in its own interpreter so a fault stays with that lift."""
    command = [
        sys.executable,
        "-m",
        "sidlifter.recovery.benchmark",
        "--one",
        path,
        output,
    ]
    try:
        done = subprocess.run(
            command + options, timeout=TIMEOUT, capture_output=True, check=False
        )
    except subprocess.TimeoutExpired:
        done = None
    result = stored(output.with_name("result.json"), None)
    if done and not done.returncode and result:
        return result
    return {
        "original": stored(output.with_name("original.json"), None) or {},
        "crash": {
            "type": f"exit {done.returncode}" if done else "TimeoutExpired",
            "site": "interpreter" if done else "timeout",
            "message": done.stderr.decode(errors="replace")[-500:] if done else "",
        },
    }


def select(roots, keys=None, calls=CALLS):
    """Map each case to its lift in the first root holding one."""
    chosen = {}
    for root in roots:
        sample = root / "sample.json"
        selected = (
            json.loads(sample.read_bytes())["selected"]
            if sample.exists()
            else {p.name: {} for p in root.iterdir() if p.is_dir()}
        )
        for key, meta in selected.items():
            if not key or key in (".", "..") or Path(key).name != key:
                raise ValueError(f"Invalid case name {key!r}")
            if key in chosen or (keys is not None and key not in keys):
                continue
            path = root / key / "lift.c"
            if path.exists() and path.with_suffix(".h").exists():
                status = path.with_name("status.json")
                state = json.loads(status.read_bytes()) if status.exists() else meta
                chosen[key] = (
                    path,
                    {
                        "family": meta.get("family"),
                        "interrupt": bool(state.get("interrupt")),
                        "calls": (state.get("scope", {}).get("calls") or [calls])[0],
                        "sid": meta.get("path"),
                    },
                )
    return chosen


def stored(path, mark):
    """Return a finished result, optionally only one made by the same sources."""
    try:
        row = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return row if mark is None or row.get("fingerprint") == mark else None


def final(row):
    """Count the input's metrics unless the reading copy is validated."""
    return row["after"] if row["tier"] in VALID else row["original"]["before"]


def attribution(rows):
    """Group unnamed identifiers and memory blocks by declaration and shape."""
    table = defaultdict(
        lambda: {"sites": 0, "bindings": 0, "lifts": set(), "families": set()}
    )
    for key, row in rows.items():
        residual = (
            row["residual"] if row["tier"] in VALID else row["original"]["residual"]
        )
        for cls in RESIDUAL:
            for name, detail in residual[cls].items():
                declared = "+".join(sorted(detail)) if cls == "opaque-name" else "array"
                weight = 1 if cls == "opaque-name" else detail
                entry = table[cls, declared, pattern(name)]
                entry["sites"] += weight
                entry["bindings"] += sum(detail.values()) if cls == "opaque-name" else 1
                entry["lifts"].add(key)
                entry["families"].add(row["family"])
    return [
        {
            "class": cls,
            "declared": declared,
            "pattern": shape,
            "sites": entry["sites"],
            "bindings": entry["bindings"],
            "lifts": len(entry["lifts"]),
            "families": len(entry["families"]),
        }
        for (cls, declared, shape), entry in sorted(
            table.items(), key=lambda item: -item[1]["sites"]
        )
    ]


def totals(rows, baseline):
    """Sum each arm and list the lifts where a metric rose over its reference."""
    arms = {
        "before": {key: row["original"]["before"] for key, row in rows.items()},
        "baseline": {
            key: final(baseline[key]) if key in baseline else row["original"]["before"]
            for key, row in rows.items()
        },
        "after": {key: final(row) for key, row in rows.items()},
    }
    classes = sorted(
        {name for arm in arms.values() for m in arm.values() for name in m}
    )
    result = {
        arm: {name: sum(m.get(name, 0) for m in values.values()) for name in classes}
        for arm, values in arms.items()
    }
    for reference in ARMS[:2]:
        rises = defaultdict(list)
        for key, after in arms["after"].items():
            for name in classes:
                if after.get(name, 0) > arms[reference][key].get(name, 0):
                    rises[name].append(key)
        result[f"rises_over_{reference}"] = dict(rises)
    return result


def performance(rows):
    """Sum program bytes and 6502 cycles of the validated lifts, both arms."""
    result = {arm: Counter() for arm in ("original", "reading")}
    for row in rows.values():
        first = row["original"].get("c64", {})
        if row["tier"] in VALID and "cycles" in first:
            for arm, spent in (
                ("original", first),
                ("reading", row.get("reading", first)),
            ):
                result[arm].update({k: spent[k] for k in ("bytes", "cycles", "calls")})
                result[arm]["peak"] = max(result[arm]["peak"], spent["peak"])
    return result


def causes(rows, select_cause):
    """Count lifts per cause with one example each, most frequent first."""
    found = defaultdict(list)
    for key, row in rows.items():
        for cause in select_cause(row):
            found[cause].append(key)
    return {
        cause: {"lifts": len(keys), "example": keys[0]}
        for cause, keys in sorted(found.items(), key=lambda item: -len(item[1]))
    }


def summarize(rows, baseline=None):
    """Report tiers, failure causes, per-arm totals and what remains unnamed."""
    measured = {k: row for k, row in rows.items() if "before" in row["original"]}
    known = {
        k: row
        for k, row in (baseline or {}).items()
        if "before" in row.get("original", ())
    }
    groups = {
        "overall": measured,
        "play": {k: r for k, r in measured.items() if not r["interrupt"]},
        "interrupt": {k: r for k, r in measured.items() if r["interrupt"]},
        "validated": {k: r for k, r in measured.items() if r["tier"] in VALID},
    }
    return {
        "lifts": len(rows),
        "changed": sum(row.get("changed", False) for row in rows.values()),
        "tiers": Counter(row["tier"] for row in rows.values()),
        "runs": Counter(
            row["original"].get("c64", {}).get("stage", "ran") for row in rows.values()
        ),
        "unrunnable": causes(
            rows,
            lambda row: filter(None, [row["original"].get("c64", {}).get("cause")]),
        ),
        "rejected": causes(rows, lambda row: row.get("rejected", ())),
        "reasons": causes(rows, lambda row: set(map(_reason, row.get("reasons", ())))),
        "crashes": causes(
            rows,
            lambda row: (
                [f"{row['crash']['type']} {row['crash']['site']}"]
                if "crash" in row
                else ()
            ),
        ),
        "host_differs": sorted(
            k for k, row in rows.items() if row.get("host") is False
        ),
        "performance": performance(rows),
        "totals": {name: totals(group, known) for name, group in groups.items()},
        "attribution": attribution(measured),
    }


def load(directory):
    """Read a previous run's rows for use as a per-lift reference."""
    return json.loads((directory / "results.json").read_bytes())


def run(  # pylint: disable=too-many-arguments
    roots,
    dest,
    *,
    jobs=1,
    mos=True,
    keys=None,
    baseline=None,
    stored_only=False,
    hvsc=None,
):
    """Process each selected lift, including controls with unchanged source.

    With `hvsc`, an interrupt-path lift runs against its SID on the timed machine."""
    roots = [roots] if isinstance(roots, Path) else list(roots)
    if any(dest.resolve() == root.resolve() for root in roots):
        raise ValueError("Use a separate output directory")
    chosen = select(roots, keys)
    dest.mkdir(parents=True, exist_ok=True)
    options = ([] if mos else ["--no-mos"]) + (
        ["--baseline", baseline] if baseline else []
    )

    def work(item):
        key, (path, meta) = item
        output = dest / key / "lift.c"
        result = output.with_name("result.json")
        sid = meta.pop("sid")
        timed = hvsc and meta["interrupt"] and sid and str(hvsc / sid)
        scope = (meta["calls"], timed or None)
        if stored_only:
            row = stored(result, None)
            if row is None:
                return key, None
        else:
            row = stored(result, fingerprint(mos, *map(str, scope))) or isolated(
                path,
                output,
                [*options, "--calls", str(scope[0]), *(["--sid", timed] * bool(timed))],
            )
        row.pop("stats", None)
        row.pop("fingerprint", None)
        row.update(meta)
        return key, {**row, "tier": tier(row)}

    with ThreadPoolExecutor(jobs) as pool:
        jobs = [pool.submit(work, item) for item in sorted(chosen.items())]
        rows = dict(
            job.result()
            for job in tqdm(as_completed(jobs), total=len(jobs), unit="lift")
        )
    rows = {key: row for key, row in rows.items() if row}
    summary = summarize(rows, load(baseline) if baseline else None)
    for name, data in (("results", rows), ("summary", summary)):
        (dest / f"{name}.json").write_text(
            json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf8"
        )
    show(summary)
    return rows


def show(summary):
    """Print the counts and the overall totals of each arm."""
    print(summary["lifts"], "lifts,", summary["changed"], "changed")
    print("tiers", dict(summary["tiers"]))
    for kind in ("unrunnable", "rejected", "reasons", "crashes"):
        for cause, found in summary[kind].items():
            print(kind, found["lifts"], cause, found["example"])
    print(len(summary["host_differs"]), "host objects differ")
    for arm, spent in summary["performance"].items():
        print(arm, dict(spent))
    overall = summary["totals"]["overall"]
    for metric in SHOWN:
        print(metric, *(overall[arm].get(metric, 0) for arm in ARMS))
    for reference in ARMS[:2]:
        for metric, keys in overall[f"rises_over_{reference}"].items():
            print(metric, "rises over", reference, "in", len(keys), "lifts")


def main():
    """Parse cohort and output directories."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input",
        type=Path,
        nargs="+",
        help="Cohort directories in order of precedence, each holding one "
        "directory per case and optionally sample.json",
    )
    parser.add_argument(
        "output", type=Path, help="Directory for lift pairs and results.json"
    )
    parser.add_argument("-j", "--jobs", type=int, default=1)
    parser.add_argument(
        "--no-mos", action="store_true", help="Skip C64 objects, programs and runs"
    )
    parser.add_argument("--keys", type=Path, help="JSON list restricting the cases")
    parser.add_argument(
        "--baseline", type=Path, help="Earlier output directory to compare per lift"
    )
    parser.add_argument(
        "--partial", action="store_true", help="Summarize stored results only"
    )
    parser.add_argument(
        "--hvsc",
        type=Path,
        help="C64Music root: run interrupt-path lifts on their SIDs",
    )
    parser.add_argument("--calls", type=int, default=CALLS, help=argparse.SUPPRESS)
    parser.add_argument("--sid", help=argparse.SUPPRESS)
    parser.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if args.one:
        caches = (
            [args.baseline / args.output.parent.name / "original.json"]
            if args.baseline
            else []
        )
        scope = (args.calls, args.sid)
        one(args.input[0], args.output, not args.no_mos, scope, caches)
        return
    run(
        args.input,
        args.output,
        jobs=args.jobs,
        mos=not args.no_mos,
        keys=args.keys and set(json.loads(args.keys.read_bytes())),
        baseline=args.baseline,
        stored_only=args.partial,
        hvsc=args.hvsc,
    )


if __name__ == "__main__":
    main()
