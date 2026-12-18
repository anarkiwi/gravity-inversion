"""Survey HVSC tunes through GI's proof and coverage tools, each stage's outcome per tune.

proofsurvey.py run OUT, one PSID: a seeded sample stratified by header facts, each tune's
init, play, certificate and ledger in a process of its own under call and CPU limits, one JSON
line per tune (docs/proofsurvey.md).
"""

import argparse
import contextlib
import functools
import importlib
import json
import multiprocessing
import os
import pathlib
import queue
import re
import resource
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
from awhbitahl import certificate as V
from awhbitahl import components as C
from pypsid import SidFormatError, parse_sid_header
from pysidtracker.errors import SidError
from pysidtracker.playspec.outproof import THREAD_VARS
from tqdm import tqdm
from vagrant_moses import memmap as mm

import ledger
import sidtrace
import transliterate

#: The header facts a tune's stratum is made of, in order.
STRATA = ("format", "play", "songs", "timing", "size")
#: The load size bucket edges, bytes, and their labels.
SIZES = (2048, 4096, 8192, 16384)
SIZE_LABELS = ("<2K", "2-4K", "4-8K", "8-16K", "16K+")
#: The milestones of the funnel, in order.
FUNNEL = ("init", "model", "play", "certified")
#: The milestones after certification.
AFTER = ("ledger",)
#: The play calls the play stage runs from each song state.
PLAY_CALLS = 1000
#: The CPU cycles of a PAL and an NTSC frame.
FRAME = {False: 19656, True: 17095}
#: The vectors an init may point at its own interrupt handler.
VECTORS = (0x0314, 0x0318, 0xFFFA, 0xFFFE)
#: The bytes of a header read for the index.
HEAD = 0x80
#: This module by its import name: what contained processes preload and run from, never
#: the script re-read from disk.
MODULE = "proofsurvey"
#: The paths of a summary's examples per reason.
EXAMPLES = 5
#: The outcome of a tune whose certificate a hardware read steers.
DEPENDENT = "dependent on input"
#: The calls a certificate may take.
LIMIT = 2_000_000
#: The I/O range as jennings takes ranges: every load of it is an input.
IO = ((sidtrace.IO.start, sidtrace.IO.stop),)
#: The census access kinds that load (awhbitahl `components.ACCESSES`).
LOADS = [i for i, k in enumerate(C.ACCESSES) if "load" in k or k == "read"]
#: What a dependent read's value is shown to steer, by jennings' change.
STEERS = {
    "edge": "branch",
    "access": "access",
    "ends": "call end",
    "read": "read",
    "state": "state cell",
    "reached": "reached",
    "made again": "segment",
}


class Uncertified(RuntimeError):
    """Play of a tune has no verified certificate."""


class Dependent(Uncertified):
    """Play's certificate is refused: a hardware read steers more than hardware writes;
    `sites` holds jennings' ``Dependent`` of each read site."""

    def __init__(self, play, sites):
        self.sites = tuple(sites)
        words = "; ".join(d.detail for d in self.sites)
        super().__init__(f"play at ${play:04X} depends on input: {words}")

    def json(self):
        """The JSON-ready sites: the read, its register, the change and what it steers."""
        return [
            {
                "pc": d.pc,
                "address": d.address,
                "register": mm.io_register(d.address),
                "change": d.change,
                "steers": STEERS.get(d.change, d.change),
                "at": d.at,
                "location": C.location(d.location),
                "call": d.call,
                "value": d.value,
                "detail": d.detail,
            }
            for d in self.sites
        ]


def proven(image, play, limit=None):
    """{calls, seconds, reads} of play's verified certificate from `image`, every load of I/O
    an input; raises :class:`Uncertified` (:class:`Dependent`) where none is had."""
    exclude = [(C.STACK.start, C.STACK.stop), *transliterate.VOLATILE]
    start, limit = time.time(), LIMIT if limit is None else limit
    cert = V.certify(
        image, play, limit, max_cycles=sidtrace.MAX_CYCLES, exclude=exclude, inputs=IO
    )
    got = {"calls": int(cert.calls), "seconds": round(time.time() - start, 2)}
    if isinstance(cert, V.Open):
        raise Uncertified(
            f"play at ${play:04X} has no cover point within {limit} calls"
        )
    verdict = V.verify(image, cert)
    if verdict.dependent:
        raise Dependent(play, verdict.dependent)
    if not verdict.ok:
        raise Uncertified(f"play at ${play:04X}: {verdict.failed}")
    if verdict.assumed:
        held = " ".join(C.location(a) for a in verdict.assumed)
        raise Uncertified(
            f"play at ${play:04X} assumes {held} hold what flat RAM holds"
        )
    got["reads"] = [list(r) for r in cert.reads]
    return got


def hardware(proofs):
    """The hardware outcome of certificates whose `proofs` (:func:`proven`) are given: ``none``
    (no load of I/O) or ``independent`` (loads, the ``reads`` sites, reaching only hardware
    writes)."""
    reads = sorted({tuple(r) for f in proofs for r in f.get("reads", ())})
    return {
        "hardware": "independent" if reads else "none",
        "reads": [list(r) for r in reads],
    }


def bucket(value, edges, labels):
    """The label of the bucket of `value` among ascending `edges`."""
    return labels[int(np.searchsorted(np.asarray(edges), value, side="right"))]


def facts(head, size):
    """The header facts of a tune from its first bytes `head` and file `size`: addresses,
    songs, speed and flags, load bytes, and its `strata`."""
    h = parse_sid_header(head)
    start = max(h.start_song, 1)
    load = size - h.data_start
    songs = max(h.songs, 1)
    return {
        "format": h.magic.decode(),
        "load": h.real_load_address,
        "init": h.init_address,
        "play": h.play_address,
        "songs": songs,
        "start": start,
        "speed": h.speed,
        "flags": h.flags,
        "bytes": load,
        "strata": {
            "format": h.magic.decode(),
            "play": "zero" if h.play_address == 0 else "set",
            "songs": bucket(songs, (2, 5), ("1", "2-4", "5+")),
            "timing": "cia" if h.speed >> min(start - 1, 31) & 1 else "vbi",
            "size": bucket(load, SIZES, SIZE_LABELS),
        },
    }


def _seconds(text):
    """Seconds of a Songlengths ``m:ss[.mmm]`` time."""
    m, s = text.split("(")[0].split(":")
    return int(m) * 60 + float(s)


def listing(hvsc):
    """[(path under C64Music, [seconds per song])] of every tune HVSC's Songlengths.md5
    lists, in its order."""
    lines = (hvsc / "DOCUMENTS" / "Songlengths.md5").read_text("latin-1").splitlines()
    out, path = [], None
    for line in lines:
        if line.startswith("; /"):
            path = line[3:].strip()
        elif "=" in line and path is not None:
            out.append((path, [_seconds(t) for t in line.split("=", 1)[1].split()]))
            path = None
    return out


def _indexed(hvsc, item):
    """The index row of one listed tune ``(path, lengths)``."""
    path, lengths = item
    try:
        with open(hvsc / path, "rb") as f:
            head = f.read(HEAD)
            size = os.fstat(f.fileno()).st_size
        return {"path": path, "lengths": lengths, **facts(head, size)}
    except (OSError, SidError, SidFormatError) as e:
        return {"path": path, "error": f"{type(e).__name__}: {e}"}


def index(hvsc, out, jobs=8):
    """The header facts of every tune of `hvsc`, cached in `out` (``index.jsonl``)."""
    cache = out / "index.jsonl"
    if cache.exists():
        return [json.loads(line) for line in cache.read_text("utf-8").splitlines()]
    items = listing(hvsc)
    with ThreadPoolExecutor(jobs) as ex:
        rows = list(
            tqdm(
                ex.map(functools.partial(_indexed, hvsc), items),
                total=len(items),
                desc="index",
                unit="tune",
            )
        )
    out.mkdir(parents=True, exist_ok=True)
    cache.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf-8")
    return rows


def stratum(row):
    """The stratum key of an index row."""
    return tuple(row["strata"][k] for k in STRATA)


def allocate(sizes, n):
    """int [strata]: `n` draws shared over strata of `sizes` in proportion, the remainders
    to the largest fractions, each at most its stratum's size."""
    sizes = np.asarray(sizes, np.int64)
    n = min(n, int(sizes.sum()))
    quota = sizes * n / max(int(sizes.sum()), 1)
    take = np.floor(quota).astype(np.int64)
    order = np.argsort(-(quota - take), kind="stable")
    take[order[: n - int(take.sum())]] += 1
    return np.minimum(take, sizes)


def sample(rows, n, seed):
    """The rows of a seeded random sample of `n` of `rows` (those with header facts),
    stratified by :data:`STRATA` in proportion; every row where `n` is 0 or more."""
    rows = [r for r in rows if "strata" in r]
    if not n or n >= len(rows):
        return sorted(rows, key=lambda r: r["path"])
    groups = {}
    for k, r in enumerate(rows):
        groups.setdefault(stratum(r), []).append(k)
    names = sorted(groups)
    take = allocate([len(groups[k]) for k in names], n)
    rng = np.random.default_rng(seed)
    picked = [
        i
        for name, t in zip(names, take)
        for i in rng.choice(groups[name], int(t), replace=False).tolist()
    ]
    return sorted((rows[i] for i in picked), key=lambda r: r["path"])


@contextlib.contextmanager
def spied(limit, seen):
    """Certification within `limit` calls, each certificate and verdict jennings gives
    recorded in `seen` (``cert``, ``verdict``), for the duration."""
    certify, verify = V.certify, V.verify

    def cert(*args, **kw):
        seen["cert"] = certify(*args, **kw)
        return seen["cert"]

    def judge(*args, **kw):
        seen["verdict"] = verify(*args, **kw)
        return seen["verdict"]

    V.certify, V.verify = cert, judge
    try:
        yield limit
    finally:
        V.certify, V.verify = certify, verify


class Stop(Exception):
    """A tune's survey ends at a reported outcome."""

    def __init__(self, outcome, detail=""):
        super().__init__(outcome)
        self.outcome, self.detail = outcome, detail


class Survey:
    """One tune's record as its stages run: `rec` holds each stage's facts, the
    milestones `reached`, and `emit(rec)` is called as each stage starts."""

    def __init__(self, data, opts, emit=None):
        self.data, self.opts = data, opts
        self.emit = emit or (lambda rec: None)
        self.rec = {"stages": {}, "reached": []}
        self.head = None

    @contextlib.contextmanager
    def stage(self, name):
        """The facts dict of stage `name`, timed in wall and CPU seconds."""
        self.rec["stage"] = name
        self.emit(self.rec)
        info, wall, cpu = {}, time.time(), time.process_time()
        self.rec["stages"][name] = info
        try:
            yield info
        finally:
            info["seconds"] = round(time.time() - wall, 3)
            info["cpu"] = round(time.process_time() - cpu, 3)

    def songs(self):
        """The 0-based songs surveyed: the start song, or every song, the start song first."""
        first = max(self.head.start_song, 1) - 1
        if self.opts.get("songs") == "all":
            return [first, *(s for s in range(self.head.songs) if s != first)]
        return [first]

    def init(self, info):
        """(play, the distinct states init leaves for the songs, the start song's first) on
        GI's machine; raises :class:`Stop` where init does not return or play is zero.
        """
        self.head = parse_sid_header(self.data)
        if self.head.magic == b"RSID" and self.head.flags & 2:
            raise Stop("init: C64 BASIC")
        songs = self.songs()
        info["returns"] = [returns(self.data, s) for s in songs]
        if not all(r["returns"] for r in info["returns"]):
            raise Stop("init does not return", f"songs {songs}")
        self.rec["reached"].append("init")
        play = sidtrace.psid_parts(self.data)[2]
        boot = bytes(sidtrace.boot_ram(self.data))
        got = transliterate.song_states(self.data, songs)
        states = list(dict.fromkeys(s.memory for s in got))
        info["states"] = len(states)
        info["timer"] = cia_timer([(a, v) for a, v, w in got[0].io if w])
        info["vectors"] = vectors(boot, states[0])
        frame = FRAME[bool(self.head.flags >> 2 & 3 == 2)]
        self.rec["multispeed"] = bool(info["timer"] and info["timer"] * 4 < frame * 3)
        if play == 0:
            raise Stop("play address zero")
        self.rec["reached"].append("model")
        return play, states

    def play(self, info, play, states):
        """Run the first play calls of each state; raises :class:`Stop` where one does not
        return. Records the I/O addresses they load."""
        calls = self.opts.get("play", PLAY_CALLS)
        io = set()
        for state in states:
            ran = C.Calls(state, play, max_cycles=sidtrace.MAX_CYCLES)
            try:
                ran.run(calls)
            except RuntimeError as e:
                info["calls"] = int(ran.calls)
                raise Stop("play does not return", str(e)) from e
            io |= set(io_loads(ran, calls).tolist())
        info["calls"] = calls
        self.rec["io"] = sorted(io)
        self.rec["reached"].append("play")

    def certify(self, info, play, states):
        """Certify play from each of `states`; raises :class:`Stop` with the reason where one
        is refused. Records each certificate's calls, seconds and form."""
        timing, seen = [], {}
        info["certify"] = timing
        with spied(self.opts.get("calls", LIMIT), seen) as limit:
            try:
                for s in states:
                    timing.append(proven(s, play, limit))
                    timing[-1]["form"] = type(seen["cert"]).__name__
            except Dependent as e:
                info["dependent"] = e.json()
                self.rec["hardware"] = "dependent"
                raise Stop(DEPENDENT, str(e)) from e
            except Uncertified as e:
                raise refusal(seen, str(e)) from e
            except RuntimeError as e:
                why = "a call does not return" if "not its RTS" in str(e) else str(e)
                raise Stop(f"certify: {generic(why)}", str(e)) from e
        hard = hardware(timing)
        info["reads"], self.rec["hardware"] = hard["reads"], hard["hardware"]
        self.rec["reached"].append("certified")

    def account(self, info):
        """The ledger's union class totals, with synth's side outcomes, the entries, unrun code
        candidates and unexplained runs, in `info`."""
        r = ledger.Runs(self.data)
        union = r.classes()
        candidates, rest = ledger.left_over(union, r.mem, r)
        info["union"] = ledger.counts(union)
        info["sides"] = ledger.outcomes(r.sides)
        info["image"] = int(r.span.sum())
        info["entries"] = [s["kind"] for s in r.slots]
        info["candidates"] = sum(c["run"][1] - c["run"][0] + 1 for c in candidates)
        info["unexplained"] = sum(u["run"][1] - u["run"][0] + 1 for u in rest)
        info["unexplained_runs"] = len(rest)
        self.rec["reached"].append("ledger")

    def run(self):
        """The record: each stage to the first outcome that stops it."""
        try:
            with self.stage("init") as info:
                play, states = self.init(info)
            with self.stage("play") as info:
                self.play(info, play, states)
            with self.stage("certificate") as info:
                self.certify(info, play, states)
            self.rec["outcome"] = "certified"
            if self.opts.get("ledger", True):
                with self.stage("ledger") as info:
                    self.account(info)
        except Stop as e:
            self.rec["outcome"], self.rec["detail"] = e.outcome, e.detail
        except MemoryError:
            self.rec["outcome"] = "memory"
            self.rec["detail"] = self.rec.get("stage")
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.rec["error"] = {
                "stage": self.rec.get("stage"),
                "type": type(e).__name__,
                "message": str(e)[:500],
            }
            self.rec.setdefault("outcome", "tool error")
        self.rec.pop("stage", None)
        return self.rec


def survey(data, opts=None, emit=None):
    """The record of one tune `data` (PSID or RSID bytes) through each stage under `opts`
    (``songs``, ``play``, ``calls``, ``ledger``); `emit(rec)` as each starts.
    """
    return Survey(data, opts or {}, emit).run()


def returns(data, song):
    """{returns, cycles} of init of 0-based `song` on sidtrace's PSID machine within
    sidtrace's cycle limit."""
    box = {}

    def run_init(mpu, _mem, init, a, max_cycles):
        depth, start = mpu.sp, mpu.processorCycles
        mpu.run_to_rts(init, a, max_cycles)
        box["cycles"] = int(mpu.processorCycles - start)
        box["returns"] = bool(mpu.sp >= depth and box["cycles"] < max_cycles)

    sidtrace.boot(data, song, run_init=run_init)
    return box


def cia_timer(writes):
    """The CIA 1 timer A latch the last ``$DC04``/``$DC05`` of `writes` set, None where
    init sets neither."""
    lo = [v for a, v in writes if a == 0xDC04]
    hi = [v for a, v in writes if a == 0xDC05]
    return (lo[-1] if lo else 0) | (hi[-1] if hi else 0) << 8 if lo or hi else None


def vectors(boot, state):
    """{vector: address} of the :data:`VECTORS` whose bytes in `state` differ from `boot`."""
    return {
        f"{v:04X}": state[v] | state[v + 1] << 8
        for v in VECTORS
        if boot[v : v + 2] != state[v : v + 2]
    }


def io_loads(ran, calls):
    """int64: the I/O addresses the first `calls` calls of jennings ``Calls`` `ran` load."""
    acc = ran.seen("accesses", calls)[0].astype(np.int64)
    addr = acc[np.isin(acc >> 16 & 7, LOADS)] & 0xFFFF
    return np.unique(addr[(addr >= sidtrace.IO.start) & (addr < sidtrace.IO.stop)])


def generic(text):
    """`text` with its addresses and numbers as ``#``: a reason shared across tunes."""
    return re.sub(r"\$[0-9A-Fa-f]+|\b\d+\b", "#", text)


def refusal(seen, message):
    """The :class:`Stop` of a certificate :func:`proven` refused with `message`, from the
    jennings certificate and verdict `seen` last."""
    if isinstance(seen.get("cert"), V.Open):
        return Stop("no cover point", seen["cert"].segments or message)
    verdict = seen.get("verdict")
    if verdict is not None and not verdict.ok:
        return Stop(f"verify: {verdict.failed}", verdict.detail)
    return Stop("verify: assumed", message)


def _limit(cpu):
    """Set this process's CPU soft limit to `cpu` seconds past what it has used."""
    used = resource.getrusage(resource.RUSAGE_SELF)
    spent = used.ru_utime + used.ru_stime
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    soft = int(spent + cpu) + 1
    resource.setrlimit(resource.RLIMIT_CPU, (min(soft, hard), hard))


def confine(limits, hard):
    """Contain this process: stderr discarded, no core dumped, on ``limits["cpus"]``, within
    ``limits["cpu"]`` CPU seconds (`hard` at most) and ``limits["memory"]`` GB."""
    os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if limits.get("cpus"):
        os.sched_setaffinity(0, limits["cpus"])
    resource.setrlimit(resource.RLIMIT_CPU, (int(limits["cpu"]) + 1, int(hard)))
    gb = limits.get("memory")
    if gb:
        resource.setrlimit(resource.RLIMIT_AS, (gb << 30, gb << 30))


def child(conn, path, opts, limits):
    """A contained tune's process: its CPUs and limits set, no core dumped, each stage's
    record sent on `conn`."""
    confine(limits, limits["cpu"] + limits["after"] + 30)
    report(conn, path, opts, limits, _limit)


def report(conn, path, opts, limits, limit):
    """Send the records of the tune at `path` on `conn` as each stage starts, then the
    last marked done; `limit(seconds)` grants each stage after certification its CPU."""
    budget = {"ledger": limits["after"]}

    def emit(rec):
        if rec["stage"] in budget:
            limit(budget[rec["stage"]])
        conn.send(rec)

    rec = survey(pathlib.Path(path).read_bytes(), opts, emit)
    conn.send({**rec, "done": True})


def contained(path, opts, limits, ctx, module=MODULE):
    """The record of the tune at `path` surveyed by `module`'s ``child`` in a process of
    `ctx` under `limits` (``cpu``, ``after`` seconds, ``memory`` GB, ``wall``
    seconds); a process killed or ended marks the stage it was in."""
    recv, send = ctx.Pipe(duplex=False)
    target = importlib.import_module(module).child
    proc = ctx.Process(target=target, args=(send, path, opts, limits), daemon=True)
    start = time.time()
    proc.start()
    send.close()
    rec, why = {"stages": {}, "reached": []}, None
    while rec.get("done") is None:
        left = start + limits["wall"] - time.time()
        if left <= 0:
            proc.kill()
            why = "wall"
            break
        try:
            if recv.poll(min(left, 5)):
                rec = recv.recv()
        except (EOFError, OSError):
            break
    proc.join()
    recv.close()
    code = proc.exitcode
    proc.close()
    return ended(rec, why, code, time.time() - start)


def ended(rec, why, code, seconds):
    """`rec` completed for a process that exited with `code`: killed by the wall clock
    (`why`), its CPU limit, or a signal, the stage it was in named; a record sent done
    stands whatever the code."""
    finished = rec.get("done", False)
    rec = {k: v for k, v in rec.items() if k != "done"}
    rec["seconds"] = round(seconds, 2)
    if finished or ("stage" not in rec and code == 0):
        return rec
    if why is None:
        why = (
            "cpu" if code == -24 else f"exit {code}" if code >= 0 else f"signal {-code}"
        )
    killed = "timeout" if why in ("wall", "cpu") else "crash"
    rec["killed"] = {"stage": rec.pop("stage", None), "why": why}
    if "outcome" not in rec:
        rec["outcome"] = killed
        rec["detail"] = f"{why} in {rec['killed']['stage']}"
    return rec


def done(path):
    """The records of the JSON lines file at `path`, by tune path."""
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text("utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            out[r["path"]] = r
    return out


def threads():
    """Set each numpy thread-count variable to 2 where unset."""
    for v in THREAD_VARS:
        os.environ.setdefault(v, "2")


def context(module=MODULE):
    """The forkserver context tunes are contained in, `module` preloaded."""
    threads()
    ctx = multiprocessing.get_context("forkserver")
    ctx.set_forkserver_preload([module])
    return ctx


def slots(cpus, jobs):
    """`jobs` disjoint groups of the CPUs `cpus`, as even as they divide, one per job."""
    cpus = sorted(cpus)
    size = max(1, len(cpus) // jobs)
    return [cpus[k * size % len(cpus) :][:size] for k in range(jobs)]


def survey_all(  # pylint: disable=too-many-arguments
    todo, hvsc, out, opts, limits, *, jobs, module=MODULE
):
    """Survey each row of `todo` contained by `module`, `jobs` at a time each on its own
    CPUs, each record appended to `out` as it completes with the row's header facts."""
    ctx, free = context(module), queue.Queue()
    for group in slots(os.sched_getaffinity(0), jobs):
        free.put(group)

    def one(row):
        group = free.get()
        try:
            lim = {**limits, "cpus": group}
            return contained(str(hvsc / row["path"]), opts, lim, ctx, module)
        finally:
            free.put(group)

    with ThreadPoolExecutor(jobs) as ex, out.open("a", encoding="utf-8") as f:
        futs = {ex.submit(one, r): r for r in todo}
        for fut in tqdm(
            as_completed(futs), total=len(futs), desc="survey", unit="tune"
        ):
            row = futs[fut]
            f.write(json.dumps({**row, **fut.result(), "path": row["path"]}) + "\n")
            f.flush()


def _limits(args):
    """The per-tune limits of the parsed `args`."""
    lim = {"cpu": args.cpu, "after": args.cpu_after, "memory": args.memory}
    lim["wall"] = args.wall or 3 * (lim["cpu"] + lim["after"]) + 60
    return lim


def log_run(out, kind, extra):
    """Append one invocation's settings and host load to `out`/runs.jsonl."""
    row = {"kind": kind, "time": time.time(), "load": os.getloadavg(), **extra}
    with (out / "runs.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def cmd_run(args):
    """The ``run`` command: index, sample (or the tunes `--only` lists) and survey,
    resumable."""
    out = args.out
    rows = index(args.hvsc, out)
    if args.only:
        listed = set(args.only.read_text("utf-8").split())
        rows = sample([r for r in rows if r["path"] in listed], 0, args.seed)
    else:
        rows = sample(rows, 0 if args.all else args.n, args.seed)
    tunes = out / "tunes.jsonl"
    have = done(tunes)
    todo = [r for r in rows if r["path"] not in have]
    opts = {"songs": args.songs, "play": args.play, "calls": args.calls}
    limits = _limits(args)
    meta = {"seed": args.seed, "n": len(rows), "opts": opts, "limits": limits}
    log_run(out, "run start", {**meta, "jobs": args.jobs, "todo": len(todo)})
    survey_all(todo, args.hvsc, tunes, opts, limits, jobs=args.jobs)
    log_run(out, "run end", meta)
    return 0


def cmd_one(args):
    """The ``one`` command: one tune's record, in this process with no limits."""
    opts = {"songs": args.songs, "play": args.play, "calls": args.calls}
    print(json.dumps(survey(args.psid.read_bytes(), opts), indent=1))
    return 0


def _common(p):
    """Add the options every survey command shares to parser `p`."""
    p.add_argument("--songs", choices=("default", "all"), default="default")
    p.add_argument("--play", type=int, default=PLAY_CALLS, help="play calls run")
    p.add_argument("--calls", type=int, default=LIMIT, help="certificate calls")


def _contained(p):
    """Add the options of the commands that contain tunes to parser `p`."""
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--hvsc", type=pathlib.Path, default=HVSC)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument(
        "--jobs", type=int, default=max(1, len(os.sched_getaffinity(0)) // 2)
    )
    p.add_argument("--cpu", type=float, default=300, help="CPU s: init to certificate")
    p.add_argument("--cpu-after", type=float, default=300, help="CPU s: ledger")
    p.add_argument("--memory", type=int, default=8, help="address space GB per tune")
    p.add_argument("--wall", type=float, default=0, help="wall s per tune (0: derived)")
    _common(p)


#: The HVSC tree the survey reads by default.
HVSC = pathlib.Path("/scratch/datasets/hvsc/C64Music")


def main(argv=None):
    """Command line entry."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="sample and survey")
    _contained(p)
    p.add_argument("-n", type=int, default=1000, help="tunes sampled")
    p.add_argument("--all", action="store_true", help="every tune")
    p.add_argument("--only", type=pathlib.Path, help="file of the tune paths to survey")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("one", help="one tune's record")
    p.add_argument("psid", type=pathlib.Path)
    _common(p)
    p.set_defaults(func=cmd_one)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
