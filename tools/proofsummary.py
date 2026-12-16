"""The summary of a proof survey (tools/proofsurvey.py): funnel, strata, times, reasons, I/O.

proofsummary.py OUT: printed and saved as OUT/summary.txt. Each function takes the survey's
per-tune records (JSON lines of ``tunes.jsonl``) and gives rows or printed lines.
"""

import argparse
import collections
import json
import pathlib
import time

import numpy as np

from proofsurvey import (
    AFTER,
    DEPENDENT,
    EXAMPLES,
    FUNNEL,
    SIZE_LABELS,
    STRATA,
    done,
    generic,
)

#: The percentiles each distribution shows, then its maximum.
PERCENTILES = (50, 90, 99)
#: The I/O addresses each table shows at most.
TOP = 20
#: The words of each hardware outcome of a certified tune.
HARDWARE = {"none": "no hardware load", "independent": "input-independent"}


def percent(k, n):
    """`k` of `n` as a percent, one decimal; 0 where `n` is 0."""
    return round(100 * k / n, 1) if n else 0.0


def funnel(records, steps=FUNNEL):
    """``(milestone, tunes, % of sampled, % of the step before)`` from ``sampled`` through
    `steps`."""
    n, before, out = (
        len(records),
        len(records),
        [("sampled", len(records), 100.0, 100.0)],
    )
    for step in steps:
        k = sum(step in r["reached"] for r in records)
        out.append((step, k, percent(k, n), percent(k, before)))
        before = k
    return out


def value(r, key):
    """The stratum value of record `r` for `key` (a :data:`STRATA` key or ``multispeed``)."""
    if key == "multispeed":
        return (
            "unknown" if "multispeed" not in r else "yes" if r["multispeed"] else "no"
        )
    return r["strata"][key]


def breakdown(records, key, steps=FUNNEL):
    """``(value, sampled, [(tunes, % of sampled)] per step)`` of the records by `key`'s
    value, in value order."""
    groups = {}
    for r in records:
        groups.setdefault(value(r, key), []).append(r)
    return [
        (v, len(g), [(k, percent(k, len(g))) for _, k, _, _ in funnel(g, steps)[1:]])
        for v, g in sorted(groups.items(), key=lambda kv: _order(kv[0]))
    ]


def _order(v):
    """The sort key of a stratum value: load sizes ascending, the rest by name."""
    return (SIZE_LABELS.index(v), "") if v in SIZE_LABELS else (len(SIZE_LABELS), v)


def spread(values):
    """``(n, p50, p90, p99, max)`` of `values`; zeros where there are none."""
    x = np.asarray(values, float)
    if not x.size:
        return (0, *(0.0 for _ in PERCENTILES), 0.0)
    top = round(float(x.max()), 3)
    return (x.size, *np.percentile(x, PERCENTILES).round(3).tolist(), top)


def certificates(records):
    """``(calls, seconds, forms)`` of the certified records: per tune the calls and
    seconds its certificates took, summed over its states, and the forms counted."""
    calls, seconds, forms = [], [], collections.Counter()
    for r in records:
        if "certified" not in r["reached"]:
            continue
        cert = r["stages"]["certificate"]["certify"]
        calls.append(sum(c["calls"] for c in cert))
        seconds.append(r["stages"]["certificate"]["seconds"])
        forms.update(c.get("form", "?") for c in cert)
    return calls, seconds, forms


def reason(r):
    """The reason of record `r`: its outcome, with the stage and why for a kill, and the
    kind of search that found no cover point."""
    k = r.get("killed")
    if k is not None:
        return f"{r['outcome']}: {k['why']} in {k['stage']}"
    if r["outcome"] == "no cover point" and ":" in r.get("detail", ""):
        return f"{r['outcome']}: {r['detail'].split(':', 1)[0]}"
    return r["outcome"]


def reasons(records):
    """{reason: (tunes, first :data:`EXAMPLES` paths)} of the records not certified, the
    most common first."""
    out = {}
    for r in sorted(records, key=lambda r: r["path"]):
        if r["outcome"] != "certified":
            why = reason(r)
            n, ex = out.get(why, (0, []))
            out[why] = (n + 1, ex if len(ex) >= EXAMPLES else [*ex, r["path"]])
    return dict(sorted(out.items(), key=lambda kv: (-kv[1][0], kv[0])))


def hardware(records):
    """{hardware outcome: tunes} of the certified records: ``none`` (no load of I/O) and
    ``independent`` (hardware read, reaching only hardware writes)."""
    count = collections.Counter(
        r.get("hardware", "?") for r in records if "certified" in r["reached"]
    )
    return dict(sorted(count.items()))


def dependence(records):
    """[(register, what it steers, tunes, sites, an example path, its site's words)] of the
    dependent sites of the records refused as dependent on input, the most tunes first.
    """
    rows = {}
    for r in sorted(records, key=lambda r: r["path"]):
        sites = r["stages"].get("certificate", {}).get("dependent", ())
        for key in {(d["register"], d["steers"]) for d in sites}:
            n, k, ex = rows.get(key, (0, 0, None))
            mine = [d for d in sites if (d["register"], d["steers"]) == key]
            ex = ex or (r["path"], mine[0]["detail"])
            rows[key] = (n + 1, k + len(mine), ex)
    return [
        (f"${reg:04X}", steers, n, k, *ex)
        for (reg, steers), (n, k, ex) in sorted(
            rows.items(), key=lambda kv: (-kv[1][0], kv[0])
        )
    ]


def io_table(records, certified):
    """[(address, tunes)] of the I/O addresses play loads, over the records whose play
    returns and that are (`certified`) or are not certified, the most read first."""
    count = collections.Counter()
    for r in records:
        if "play" in r["reached"] and ("certified" in r["reached"]) == certified:
            count.update(r.get("io", ()))
    return sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))


def ledger_fractions(records):
    """``(untouched, unexplained)``: per tune with a ledger, the union's never-touched
    bytes and the unexplained bytes as fractions of its image."""
    untouched, unexplained = [], []
    for r in records:
        led = r["stages"].get("ledger", {})
        if "union" in led:
            untouched.append(led["union"]["untouched"] / led["image"])
            unexplained.append(led["unexplained"] / led["image"])
    return untouched, unexplained


def classes(records):
    """``({class: bytes}, image bytes, entries per tune, {entry kind: slots})`` summed
    over the tunes with a ledger."""
    total, image, each, kinds = collections.Counter(), 0, [], collections.Counter()
    for r in records:
        led = r["stages"].get("ledger", {})
        if "union" in led:
            total.update(led["union"])
            image += led["image"]
            each.append(len(led["entries"]))
            kinds.update(led["entries"])
    return dict(total), image, each, dict(kinds)


def errors(records):
    """{(stage, type, message with numbers as #): (tunes, an example path)} of tool
    errors, and of the processes killed past certification by stage and why."""
    out = {}
    for r in sorted(records, key=lambda r: r["path"]):
        if "error" in r:
            e = r["error"]
            key = (e["stage"], e["type"], generic(e["message"])[:160])
        elif "killed" in r and r["outcome"] == "certified":
            key = (r["killed"]["stage"], "killed", r["killed"]["why"])
        else:
            continue
        n, ex = out.get(key, (0, r["path"]))
        out[key] = (n + 1, ex)
    return dict(sorted(out.items(), key=lambda kv: -kv[1][0]))


def table(head, rows):
    """Aligned text lines of `rows` under `head`."""
    cells = [[str(c) for c in head], *([str(c) for c in row] for row in rows)]
    width = [max(len(row[k]) for row in cells) for k in range(len(head))]
    return ["  ".join(c.ljust(w) for c, w in zip(row, width)).rstrip() for row in cells]


def _spread_rows(named):
    """Rows of :func:`spread` per ``(name, values)``."""
    return [(name, *spread(values)) for name, values in named]


SPREAD = ("measure", "n", "p50", "p90", "p99", "max")


def _runs(runs):
    """Lines of the run log: each invocation's time, settings and host load."""
    out = []
    for r in runs:
        when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["time"]))
        load = " ".join(f"{x:.1f}" for x in r["load"])
        rest = {k: v for k, v in r.items() if k not in ("kind", "time", "load")}
        out.append(f"{r['kind']} {when} UTC load {load}: {json.dumps(rest)}")
    return out


def _funnels(records):
    """Lines of the funnel and its breakdown by each stratum."""
    out = ["## Funnel", ""]
    out += table(("milestone", "tunes", "% sampled", "% previous"), funnel(records))
    out += [
        f"  certified, {HARDWARE.get(h, h)}: {k} ({percent(k, len(records))}% sampled)"
        for h, k in hardware(records).items()
    ]
    after = funnel(records, ("certified", *AFTER))[2:]
    out += [f"  then {s}: {k} ({p}% sampled)" for s, k, p, _ in after]
    for key in (*STRATA, "multispeed"):
        rows = [
            (v, n, *(f"{k} ({p}%)" for k, p in steps))
            for v, n, steps in breakdown(records, key)
        ]
        out += ["", f"### By {key}", ""]
        out += table((key, "sampled", *FUNNEL), rows)
    return out


def _certificates(records):
    """Lines of the certificate calls and seconds and the ledger distributions."""
    calls, seconds, forms = certificates(records)
    untouched, unexplained = ledger_fractions(records)
    sides = collections.Counter()
    for r in records:
        sides.update(r["stages"].get("ledger", {}).get("sides", {}))
    out = ["", "## Certified tunes", ""]
    out.append("forms: " + ", ".join(f"{k} {n}" for k, n in sorted(forms.items())))
    out.append("sides: " + ", ".join(f"{k} {n}" for k, n in sorted(sides.items())))
    out += table(
        SPREAD,
        _spread_rows(
            (
                ("certificate calls", calls),
                ("certificate seconds", seconds),
                ("ledger: untouched / image", untouched),
                ("ledger: unexplained / image", unexplained),
            )
        ),
    )
    total, image, each, kinds = classes(records)
    out += ["", "### Ledger classes in union, summed", ""]
    rows = [(k, n, percent(n, image)) for k, n in total.items()]
    out += table(("class", "bytes", "% image"), [*rows, ("image", image, 100.0)])
    out += table(SPREAD, _spread_rows((("entries found", each),)))
    out.append(
        "entry kinds: " + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items()))
    )
    return out


def _reasons(records):
    """Lines of the failure reasons and the I/O address tables."""
    out = ["", "## Reasons not certified", ""]
    for why, (n, ex) in reasons(records).items():
        out.append(f"{n:5}  {why}")
        out += [f"         {p}" for p in ex]
    out += ["", f"## Sites of tunes {DEPENDENT}", ""]
    out += table(
        ("register", "steers", "tunes", "sites", "example", "site"),
        dependence(records),
    )
    for label, certified in (("refused", False), ("certified", True)):
        rows = [(f"${a:04X}", n) for a, n in io_table(records, certified)[:TOP]]
        out += ["", f"## I/O play loads, {label} tunes", ""]
        out += table(("address", "tunes"), rows)
    return out


def _errors(records):
    """Lines of the tool errors."""
    out = ["", "## Tool errors and kills past certification", ""]
    for (stage, kind, msg), (n, ex) in errors(records).items():
        out += [f"{n:5}  {stage}: {kind}: {msg}", f"         {ex}"]
    return out


def summary(out):
    """The printed summary of the survey in directory `out`."""
    records = list(done(out / "tunes.jsonl").values())
    runs = [json.loads(x) for x in (out / "runs.jsonl").read_text("utf-8").splitlines()]
    lines = ["# Proof survey", "", *_runs(runs), ""]
    lines += _funnels(records) + _certificates(records) + _reasons(records)
    return lines + _errors(records)


def main(argv=None):
    """Command line entry."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    ap.add_argument("out", type=pathlib.Path)
    args = ap.parse_args(argv)
    text = "\n".join(summary(args.out))
    (args.out / "summary.txt").write_text(text + "\n", "utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
