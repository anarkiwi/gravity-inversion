"""Survey HVSC tunes through tools/orbitflow.py: each tune's state machines and their roles.

orbitsurvey.py run OUT: a seeded sample stratified as tools/proofsurvey.py's, each tune's orbit
and roles in a contained process under CPU, memory and wall limits, one JSON line per tune;
orbitsurvey.py summary OUT: outcomes, role distributions and ground truth agreement.
"""

import json
import os
import pathlib
import time
from collections import Counter

from pypsid import parse_sid_header

import orbitflow
import proofsurvey
import runscope
from proofsummary import percent

#: This module by its import name, preloaded by the contained processes.
MODULE = "orbitsurvey"
#: The roles that name no behaviour of their own.
CATCH_ALL = ("flag",)
#: The paths of a summary's examples per reason.
EXAMPLES = proofsurvey.EXAMPLES


def compact(q):
    """``{nodes: {name: [kind, voice]}, edges: [[u, v, kind, weight]]}`` of a state machine
    graph."""
    return {
        "nodes": {n: [d["kind"], d.get("voice")] for n, d in q.nodes(data=True)},
        "edges": [[u, v, d["kind"], d["weight"]] for u, v, d in q.edges(data=True)],
    }


def survey(data, opts=None, emit=None):
    """The record of one tune `data` (PSID or RSID bytes): its orbit, machine graph and
    :func:`orbitflow.report`, or the outcome that stopped it; `emit(rec)` as each stage
    starts."""
    opts, emit = opts or {}, emit or (lambda rec: None)
    rec, began = {"stages": {}}, {}

    def stage(name):
        rec["stage"], began[name] = name, time.process_time()
        emit(rec)

    try:
        head = parse_sid_header(data)
        song = max(head.start_song, 1) - 1
        if head.magic == b"RSID" and head.flags & 2:
            raise proofsurvey.Stop("init: C64 BASIC")
        if head.play_address == 0:
            raise proofsurvey.Stop("play address zero")
        stage("init")
        if not proofsurvey.returns(data, song)["returns"]:
            raise proofsurvey.Stop("init does not return")
        stage("orbit")
        scope = runscope.Asked(**opts.get("scope", {}))
        orbit = orbitflow.observe(data, song, opts.get("limit", orbitflow.LIMIT), scope)
        stage("machines")
        q = orbitflow.machine_graph(orbit)
        stage("report")
        rec["report"] = orbitflow.report(q, orbit)
        rec["graph"] = compact(q)
        rec["outcome"] = "ok"
    except proofsurvey.Stop as e:
        rec["outcome"], rec["detail"] = e.outcome, e.detail
    except MemoryError:
        rec["outcome"], rec["detail"] = "memory", rec.get("stage")
    except RuntimeError as e:
        rec["outcome"] = f"{rec.get('stage')}: {proofsurvey.generic(str(e))[:120]}"
        rec["detail"] = str(e)[:500]
    except Exception as e:  # pylint: disable=broad-exception-caught
        rec["outcome"] = "tool error"
        rec["error"] = {
            "stage": rec.get("stage"),
            "type": type(e).__name__,
            "message": str(e)[:500],
        }
    ends = [*list(began.values())[1:], time.process_time()]
    rec["stages"] = {k: round(e - b, 3) for (k, b), e in zip(began.items(), ends)}
    rec.pop("stage", None)
    return rec


def child(conn, path, opts, limits):
    """A contained tune's process (:func:`proofsurvey.confine`), each stage's record sent
    on `conn`."""
    proofsurvey.confine(limits, limits["cpu"] + 5)
    rec = survey(pathlib.Path(path).read_bytes(), opts, conn.send)
    conn.send({**rec, "done": True})


def rows_of(args):
    """The index rows to survey: the paths ``--only`` lists (relative to ``--hvsc`` or
    absolute), else a seeded stratified sample of ``-n``."""
    rows = proofsurvey.index(args.hvsc, args.out)
    if args.only:
        listed = args.only.read_text("utf-8").split()
        by = {r["path"]: r for r in rows}
        return [by.get(p, {"path": p}) for p in listed]
    return proofsurvey.sample(rows, args.n, args.seed)


def cmd_run(args):
    """The ``run`` command: sample and survey, resumable."""
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    rows = rows_of(args)
    tunes = out / "tunes.jsonl"
    have = proofsurvey.done(tunes)
    todo = [r for r in rows if r["path"] not in have]
    limits = {"cpu": args.cpu, "memory": args.memory, "wall": args.wall}
    opts = {"limit": args.limit, "scope": proofsurvey.scope_opts(args)}
    meta = {"seed": args.seed, "n": len(rows), "opts": opts, "limits": limits}
    proofsurvey.log_run(
        out, "run start", {**meta, "jobs": args.jobs, "todo": len(todo)}
    )
    proofsurvey.survey_all(
        todo, args.hvsc, tunes, opts, limits, jobs=args.jobs, module=MODULE
    )
    proofsurvey.log_run(out, "run end", meta)
    return 0


def machines(records):
    """``(record, name, machine)`` of every machine of the surveyed records."""
    return [
        (r, n, m)
        for r in records
        if r.get("outcome") == "ok"
        for n, m in r["report"]["machines"].items()
    ]


def distribution(records):
    """``{role: (machines, tunes)}`` over the records' machines, ``total`` their sum."""
    ms = machines(records)
    by = Counter(m["role"] for _, _, m in ms)
    tunes = Counter()
    for r in records:
        if r.get("outcome") == "ok":
            tunes.update({m["role"] for m in r["report"]["machines"].values()})
    out = {k: (v, tunes[k]) for k, v in by.most_common()}
    out["total"] = (len(ms), sum(r.get("outcome") == "ok" for r in records))
    return out


def shapes(records):
    """``{(role, shape): machines}`` over the records' machines."""
    return dict(
        Counter(
            (m["role"], m.get("shape")) for _, _, m in machines(records)
        ).most_common()
    )


def tracker_roles(records):
    """``{tracker role: machines}`` over the records' machines, ``none`` for those with
    none."""
    out = Counter()
    for _, _, m in machines(records):
        out.update([t.split(" (")[0] for t in m["tracker"]] or ["none"])
    return dict(out.most_common())


def copies(records):
    """``(split, voiced)``: machines lying in one voice, and those of them with a machine of
    the same role, register groups and shape in another voice of their tune (per-voice copies
    left apart)."""
    split = voiced = 0
    for r in records:
        if r.get("outcome") != "ok":
            continue
        by = {}
        for m in r["report"]["machines"].values():
            if m["voice"] is not None:
                key = (m["role"], tuple(m["groups"]), m.get("shape"))
                by.setdefault(key, []).append(m["voice"])
        for vs in by.values():
            voiced += len(vs)
            split += len(vs) if len(set(vs)) > 1 else 0
    return split, voiced


def untagged(records):
    """``{role: (machines without a tracker role, machines)}``."""
    out = {}
    for _, _, m in machines(records):
        k, n = out.get(m["role"], (0, 0))
        out[m["role"]] = (k + (not m["tracker"]), n + 1)
    return out


def outcomes(records):
    """``[(outcome, tunes, example paths)]``, most common first."""
    by = {}
    for r in records:
        by.setdefault(r.get("outcome", "unknown"), []).append(r["path"])
    return sorted(
        ((k, len(v), v[:EXAMPLES]) for k, v in by.items()), key=lambda t: -t[1]
    )


def tags(m):
    """A machine's labels: its role, shape and tracker roles (groups dropped)."""
    return {m["role"], m.get("shape"), *(t.split(" (")[0] for t in m["tracker"])} - {
        None
    }


def agreement(records, truth):
    """``{tune: (agreeing, judged, absent, [(cell, expected, assigned)])}``: per tune of
    `truth` (``{tune path: {cell: [labels]}}``), its labelled cells some machine holds,
    those whose machine carries an expected label (:func:`tags`), and the rest."""
    by = {r["path"]: r for r in records}
    out = {}
    for tune, cells in truth.items():
        r = by.get(tune)
        found = {}
        if r is not None and r.get("outcome") == "ok":
            for m in r["report"]["machines"].values():
                for c in m["members"]:
                    found[c] = sorted(tags(m))
        rows = [(c, want, found[c]) for c, want in cells.items() if c in found]
        ok = sum(bool(set(want) & set(got)) for _, want, got in rows)
        out[tune] = (ok, len(rows), len(cells) - len(rows), rows)
    return out


def summary(records, truth=None):
    """The summary lines of a survey's records: outcomes, role and tracker role
    distributions, the catch-all share and, given `truth`, agreement per tune."""
    lines = [f"tunes {len(records)}", "", "outcome: tunes, examples"]
    for k, n, ex in outcomes(records):
        lines.append(f"  {k}: {n}  {', '.join(ex[:2])}")
    dist = distribution(records)
    total, ok = dist.pop("total")
    lines += ["", f"roles over {total} machines of {ok} tunes: machines (%), tunes"]
    for k, (n, t) in dist.items():
        lines.append(f"  {k}: {n} ({percent(n, total)}%), {t}")
    catch = sum(n for k, (n, _) in dist.items() if k in CATCH_ALL)
    lines.append(f"  catch-all {CATCH_ALL}: {percent(catch, total)}%")
    lines += ["", "role, shape: machines"]
    for (k, sh), n in shapes(records).items():
        lines.append(f"  {k}, {sh}: {n} ({percent(n, total)}%)")
    lines += ["", "tracker roles: machines"]
    for k, n in tracker_roles(records).items():
        lines.append(f"  {k}: {n} ({percent(n, total)}%)")
    lines += ["", "machines without a tracker role, by role"]
    for k, (n, t) in sorted(untagged(records).items()):
        lines.append(f"  {k}: {n} of {t} ({percent(n, t)}%)")
    split, voiced = copies(records)
    lines += ["", f"per-voice copies left apart: {split} of {voiced} voiced machines"]
    return lines + (scored(records, truth) if truth else [])


def scored(records, truth):
    """The summary lines of :func:`agreement`: per tune, then each labelled cell."""
    lines = ["", "ground truth: agreeing / judged (labelled cells no machine holds)"]
    for tune, (k, n, absent, rows) in agreement(records, truth).items():
        lines.append(f"  {tune}: {k}/{n} ({absent})")
        for c, want, got in rows:
            mark = "ok" if set(want) & set(got) else "--"
            lines.append(f"    {mark} {c}: want {'|'.join(want)}, got {got}")
    return lines


def cmd_summary(args):
    """The ``summary`` command: print and save OUT/summary.txt."""
    records = list(proofsurvey.done(args.out / "tunes.jsonl").values())
    truth = json.loads(args.truth.read_text("utf-8")) if args.truth else None
    text = "\n".join(summary(records, truth)) + "\n"
    (args.out / "summary.txt").write_text(text, "utf-8")
    print(text, end="")
    return 0


def _commands(sub):
    """Add the survey's commands to the subparsers `sub`."""
    p = sub.add_parser("run", help="sample and survey")
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--hvsc", type=pathlib.Path, default=proofsurvey.HVSC)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("-n", type=int, default=1000, help="tunes sampled")
    p.add_argument("--only", type=pathlib.Path, help="file of the tune paths to survey")
    p.add_argument(
        "--jobs", type=int, default=max(1, len(os.sched_getaffinity(0)) // 2)
    )
    p.add_argument("--cpu", type=float, default=300, help="CPU s per tune")
    p.add_argument("--memory", type=int, default=6, help="address space GB per tune")
    p.add_argument("--wall", type=float, default=900, help="wall s per tune")
    p.add_argument("--limit", type=int, default=orbitflow.LIMIT, help="most calls run")
    runscope.arguments(p, hvsc=False)
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("summary", help="summarise a survey")
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--truth", type=pathlib.Path, help="JSON {tune: {cell: [labels]}}")
    p.set_defaults(func=cmd_summary)


def main(argv=None):
    """Command line entry."""
    return proofsurvey.dispatch(__doc__, _commands, argv)


if __name__ == "__main__":
    raise SystemExit(main())
