"""Song-data patches that run the code of play a song never runs, each read off its guard.

walkback.py PSID... [--json PATH] [--images DIR] [--jobs N]: each one-way branch and computed
transfer is walked back through data flow to the song byte deciding it, and play run on the
song patched with the values the instructions say change it (docs/forced.md).
"""

import argparse
import bisect
import json
import os
import pathlib
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np
from deity_informant.extents import INDEXED
from jennings.coverage import RETURN
from jennings.coverage import components as C
from jennings.coverage.cfg import JMP, JSR, instruction_bytes
from jennings.dataflow import REGISTERS
from jennings.opcodes import OPCODES
from tqdm import tqdm

import forced
import liftcheck
import sidtrace
import transliterate
from pcode import FLAGS, Unsupported, evaluate, lifted, outputs, stack

#: The calls a patched run runs past the call its guard ran in.
WINDOW = 128
#: The runs of a guard in its call that are walked back.
INSTANCES = 3
#: The locations one walk visits.
NODES = 400
#: The values of a song byte run per guard run, the nearest the byte's own first.
CHOICES = 16
#: The song bytes one root is walked back to.
SOURCES = 6
#: The bases one guard is walked in.
TRIES = 3
#: The instructions one traced call may run.
STEPS = 1_000_000
#: The plain calls a tune without a certificate is walked from.
PLAIN = 1024
#: The census access kinds that load (jennings `components.ACCESSES`).
LOADS = [i for i, k in enumerate(C.ACCESSES) if "load" in k or k == "read"]
#: The thread count each numeric library gets in a pool worker.
THREADS = dict.fromkeys(
    ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"), "2"
)
RTS, JMP_IND = 0x60, 0x6C
#: The opcodes that push and pull a register: PHA, PHP; PLA, PLP.
PUSH, PULL = (0x48, 0x08), (0x68, 0x28)
CONSTANT = "value is a constant the player stores"
NO_DATA = "no song data feeds it"
TWO_BYTES = "needs two bytes at once"
NO_VALUE = "no value of the byte changes it"
REJECTED = "patched run rejected"
UNFLIPPED = "patched runs leave it one-way"
TARGET = "a transfer target the player loads"


@dataclass(frozen=True)
class Stop:
    """Where a walk stopped: the location `loc` read at `pc` in call `call`, and why."""

    call: int
    pc: int
    loc: object
    reason: str
    detail: str = ""

    def json(self):
        """The JSON-ready form."""
        loc = self.loc if isinstance(self.loc, str) else f"${self.loc:04X}"
        return {
            "call": self.call,
            "pc": self.pc,
            "loc": loc,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Source:
    """Song byte `addr`, `old` its value, a root's value is computed from through `hops`
    ``(call, record, output, input)``, the root's own first; for an input `addr` read,
    `read` is its ``(register, k)``."""

    addr: int
    old: int
    hops: tuple
    read: tuple = ()

    @property
    def key(self):
        """What a change to it sets: the address, or the input read ``(register, k)``."""
        return self.read or self.addr


@dataclass
class Trace:
    """One traced call: `records` and `regs` as :func:`records` gives them, `mem` RAM at the
    call's entry."""

    records: list
    regs: list
    mem: np.ndarray
    reads: dict = field(default_factory=dict)
    sets: dict = field(default_factory=dict)

    def outputs(self, i):
        """{location: (value inputs, address inputs)} record `i` sets."""
        return outputs(self.records[i])

    def writer(self, i, loc):
        """The last record before `i` that sets `loc`, None where none does."""
        if not self.sets:
            for j in range(len(self.records)):
                for at in self.outputs(j):
                    self.sets.setdefault(at, []).append(j)
        at = self.sets.get(loc, ())
        k = bisect.bisect_left(at, i)
        return at[k - 1] if k else None


def records(state, play, stored, inputs):  # pylint: disable=too-many-locals
    """(records, registers, reads) of one call of `play` from native machine `state`, its
    inputs from `inputs` (:class:`forced.Inputs`): per instruction ``(pc, code, loads,
    values, stores, sp, offsets of operand bytes among `stored`)`` as jennings' TraceMPU
    keeps them, ``(A, X, Y, SP, P)`` before it, and ``{record: [input reads]}``."""
    first = inputs.at().attach(C.machine(state))
    _, acc = first.run_to_rts_accesses(play, 0, sidtrace.MAX_CYCLES)
    acc = np.asarray(acc, np.int64).tolist()
    feed = inputs.at()
    m = feed.attach(C.machine(state))
    sp, mem = m.sp, np.frombuffer(memoryview(m.memory), np.uint8)
    mem[0x100 + sp] = mem[0x100 + ((sp - 1) & 0xFF)] = (RETURN - 1) & 0xFF
    m.sp, m.a, m.pc = (sp - 2) & 0xFF, 0, play
    out, regs, k, reads = [], [], 0, {}
    for _ in range(STEPS):
        if m.pc == RETURN and m.sp == sp:
            return out, regs, reads
        pc, at = m.pc, m.sp
        code = (
            mem[np.arange(pc, pc + 3) & 0xFFFF].tobytes()
            if pc > 0xFFFD
            else mem[pc : pc + 3].tobytes()
        )
        loads, stores = [], []
        while k < len(acc) and acc[k] >> 17 == pc:
            (stores if acc[k] >> 16 & 1 else loads).append(acc[k] & 0xFFFF)
            k += 1
        if code[0] in PUSH:
            stores.append(stack(at, 0))
        elif code[0] in PULL:
            loads.append(stack(at, 1))
        smc = tuple(j for j in (1, 2) if stored[(pc + j) & 0xFFFF])
        vals = mem[loads].tolist()
        regs.append((m.a, m.x, m.y, at, m.p))
        n = len(feed.reads)
        m.step()
        if len(feed.reads) > n:
            reads[len(out)] = feed.reads[n:]
            served = {a: v for a, _, _, v in feed.reads[n:]}
            vals = [served.get(a, v) for a, v in zip(loads, vals)]
        out.append((pc, code, tuple(loads), tuple(vals), tuple(stores), at, smc))
    raise RuntimeError(
        f"play at ${play:04X} does not return within {STEPS} instructions"
    )


class Base:  # pylint: disable=too-many-instance-attributes
    """A post-init image of play, `stored` the bytes play stores, its inputs `script` (as
    :class:`forced.Inputs` takes it): its calls on demand, traced, and the addresses each
    stores."""

    def __init__(self, image, play, stored, script=()):
        self.image, self.play, self.stored = bytes(image), play, stored
        self.inputs = forced.Inputs(script, image=self.image)
        self.machine, self.calls = self.inputs.at().attach(C.machine(self.image)), 0
        self.entries, self.traces, self.stores = {}, {}, {}

    def entry(self, call):
        """(a native machine at the entry of call `call`, the :class:`forced.Inputs` there)."""
        if call not in self.entries:
            below = [c for c in self.entries if c < call]
            at = max(below) if below else 0
            m, feed = self.entries[at] if below else (self.image, self.inputs)
            feed = feed.at()
            m = feed.attach(C.machine(m))
            if call > at:
                m.trajectory(self.play, 0, sidtrace.MAX_CYCLES, call - at, [self.play])
            self.entries[call] = m, feed
        return self.entries[call]

    def trace(self, call):
        """The :class:`Trace` of call `call`."""
        if call not in self.traces:
            m, feed = self.entry(call)
            ram = np.frombuffer(bytes(m.memory), np.uint8)
            rec, regs, reads = records(m, self.play, self.stored, feed)
            self.traces[call] = Trace(rec, regs, ram, reads)
        return self.traces[call]

    def last_store(self, addr, call):
        """The last call before `call` that stores `addr`, None where none does."""
        while self.calls < call:
            _, acc = self.machine.run_to_rts_accesses(self.play, 0, sidtrace.MAX_CYCLES)
            acc = np.asarray(acc, np.int64)
            for a in np.unique(acc[acc >> 16 & 1 == 1] & 0xFFFF).tolist():
                self.stores.setdefault(a, []).append(self.calls)
            self.calls += 1
        at = self.stores.get(addr, ())
        k = bisect.bisect_left(at, call)
        return at[k - 1] if k else None


@dataclass(frozen=True)
class Facts:
    """What the bases' runs show, as one walk takes it: `song` data, the `code` bytes run,
    the bytes a `table` may hold (the image but code and stored bytes), the bytes `stored`,
    the successors `known` the guard walked has gone to; `targets` gets the load sites of
    the transfer targets walked to."""

    song: np.ndarray
    code: np.ndarray
    table: np.ndarray
    stored: np.ndarray
    known: frozenset = frozenset()
    targets: set = field(default_factory=set)


def writer(base, at, loc, facts):  # pylint: disable=too-many-return-statements
    """Where the value of `loc` read by record `at` ``(call, record)`` was set: ``(call,
    record)``, or a :class:`Source` or :class:`Stop` where it is an input of the call.
    """
    call, i = at
    trace = base.trace(call)
    j = trace.writer(i, loc)
    if j is not None:
        return call, j
    pc = trace.records[i][0]
    if not isinstance(loc, int):
        return Stop(call, pc, loc, NO_DATA, "register at play's entry")
    read = next((r for r in trace.reads.get(i, ()) if r[0] == loc), None)
    if read is not None:
        return Source(loc, read[3], (), read[1:3])
    if facts.song[loc]:
        return Source(loc, int(trace.mem[loc]), ())
    if 0x100 <= loc < 0x200:
        return Stop(call, pc, loc, NO_DATA, "stack at play's entry")
    before = base.last_store(loc, call)
    if before is None:
        what = (
            "player code" if facts.code[loc] else "init's value, never stored by play"
        )
        return Stop(call, pc, loc, NO_DATA, what)
    j = base.trace(before).writer(len(base.trace(before).records), loc)
    if j is None:
        return Stop(before, pc, loc, NO_DATA, f"call {before}'s store has no data flow")
    return before, j


def _order(deps):
    """The inputs of `deps` in walking order: memory, then A, X, Y, then flags."""
    rank = {"A": 1, "X": 2, "Y": 3}
    keep = [d for d in deps if d not in ("SP", "I", "D", "B")]
    return sorted(
        keep, key=lambda d: (0, d) if isinstance(d, int) else (rank.get(d, 4), 0)
    )


def sources(base, at, loc, facts, target=False):  # pylint: disable=too-many-locals
    """The :class:`Source` s the value of `loc` read by record `at` ``(call, record)`` is
    computed from, depth first, loaded values before their addresses; with `target` (`loc`
    decides a transfer's target) an indexed table's index first, and no byte whose value
    reaches `loc` by values alone; last the :class:`Stop` of the first path."""
    todo, seen, first = [(*at, loc, (), target)], set(), None
    while todo and len(seen) < NODES:
        c, k, here, hops, whole = todo.pop()
        if (c, k, here) in seen:
            continue
        seen.add((c, k, here))
        got = writer(base, (c, k), here, facts)
        if isinstance(got, Source) and whole and not got.read:
            pc = base.trace(c).records[k][0]
            facts.targets.add(pc)
            first = first or Stop(c, pc, here, TARGET, f"loaded by ${pc:04X}")
            continue
        if isinstance(got, Source):
            yield Source(got.addr, got.old, hops, got.read)
            continue
        if isinstance(got, Stop):
            first = first or got
            continue
        c2, j = got
        rec = base.trace(c2).records[j]
        value, address = base.trace(c2).outputs(j)[here]
        vals = [(d, whole) for d in _order(value)]
        addrs = [(d, False) for d in _order(address)]
        index = target and OPCODES[rec[1][0]][1] in INDEXED
        deps = addrs + vals if index else vals + addrs
        if not deps:
            first = first or Stop(c2, rec[0], here, CONSTANT, f"set by ${rec[0]:04X}")
            continue
        todo.extend(
            (c2, j, d, hops + ((c2, j, here, d),), w) for d, w in reversed(deps)
        )
    pc = base.trace(at[0]).records[at[1]][0]
    yield first or Stop(at[0], pc, loc, NO_DATA, "walk budget spent")


def walk(base, at, loc, facts):
    """The first of :func:`sources` of `loc`, loaded values first."""
    return next(sources(base, at, loc, facts))


def walks(base, at, loc, facts):
    """(the first :data:`SOURCES` of :func:`sources` of `loc`, as a transfer target's where
    `loc` is a byte, and their stop or None)."""
    got = []
    for w in sources(base, at, loc, facts, isinstance(loc, int)):
        if isinstance(w, Stop):
            return got, w
        got.append(w)
        if len(got) == SOURCES:
            break
    return got, None


def computed(base, src, table):
    """(values, valid) of the root walked to `src` (a :class:`Source`) over every value of
    its song byte, through its hops; `table` as :func:`evaluate` takes it."""
    values, valid = np.arange(256, dtype=np.int64), np.ones(256, bool)
    for c, j, out, inp in reversed(src.hops):
        get, ok = evaluate(base.trace(c), j, inp, values, table)
        values, valid = get(out), valid & ok
    return values, valid


def _word(v):
    """The words of byte arrays ``v[0]`` (low) and ``v[1]`` (high)."""
    return v[0] | v[1] << 8


def _return(v):
    """The address an RTS goes to from pulled bytes `v`."""
    return (_word(v) + 1) & 0xFFFF


def roots(trace, i, stored):
    """(locations, seen, successor) of the guard at record `i` of `trace`: the locations
    deciding where it goes, ``seen(next)`` their values where it went to ``next``, and
    ``successor(values)``; `stored` the bytes play stores."""
    pc, code, _, _, _, sp, _ = trace.records[i]
    if code[0] == RTS:
        return (
            [stack(sp, 1), stack(sp, 2)],
            lambda n: [n - 1 & 0xFF, n - 1 >> 8],
            _return,
        )
    if code[0] in (JMP_IND, JMP, JSR):
        locs = [pc + 1, pc + 2]
        if code[0] == JMP_IND:
            ptr = code[1] | code[2] << 8
            locs = [ptr, (ptr & 0xFF00) | ((ptr + 1) & 0xFF)]
        return locs, lambda n: [n & 0xFF, n >> 8], _word
    ctrl = lifted(pc, code)[0]["ctrl"]
    name, cond = REGISTERS[ctrl[1][1]], ctrl[2]
    seen = [trace.regs[i][4] >> FLAGS[name] & 1, code[1]]
    locs = [name] + ([(pc + 1) & 0xFFFF] if stored[(pc + 1) & 0xFFFF] else [])

    def succ(v):
        off = v[1] if len(v) > 1 else seen[1]
        target = (pc + 2 + np.where(off > 127, off - 256, off)) & 0xFFFF
        return np.where(v[0] == cond, target, (pc + 2) & 0xFFFF)

    return locs, lambda _: seen, succ


def path(base, at, src, facts):
    """int [256]: per value of song byte `src` (a :class:`Source` of a root of record `at`
    ``(call, record)``), the branches run between its load and that record, their flag
    computed from it, that it sends the other way."""
    call, i = at
    load = src.hops[-1][:2] if src.hops else at
    off, tainted = np.zeros(256, np.int64), {src.addr}
    for c in sorted({h[0] for h in src.hops} | {call}):
        trace = base.trace(c)
        tainted = {t for t in tainted if isinstance(t, int)}
        for r in range(
            load[1] if c == load[0] else 0, i if c == call else len(trace.records)
        ):
            code = trace.records[r][1]
            if code[0] in forced.BRANCH:
                flag = REGISTERS[lifted(trace.records[r][0], code)[0]["ctrl"][1][1]]
                if flag in tainted:
                    off += _against(base, (c, r), flag, src.key, facts)
                continue
            for out, (value, address) in trace.outputs(r).items():
                if tainted & (value | address):
                    tainted.add(out)
                else:
                    tainted.discard(out)
    return off


def _against(base, at, flag, key, facts):
    """int [256]: 1 where the value of the song byte or input read `key` sends the branch
    at `at` ``(call, record)``, `flag` its flag, the other way."""
    w = walk(base, at, flag, facts)
    if not isinstance(w, Source) or w.key != key:
        return 0
    try:
        got, ok = computed(base, w, facts.table)
    except Unsupported:
        return 0
    went = base.trace(at[0]).regs[at[1]][4] >> FLAGS[flag] & 1
    return (~ok | (got != went)).astype(np.int64)


def _constant(found):
    """The stop of :func:`walks` result `found` where it reached no byte, at a constant."""
    stop = None if found[0] else found[1]
    return stop if stop is not None and stop.reason == CONSTANT else None


def candidates(base, at, facts):
    """(changes, stop): the :func:`_choose` song-byte changes that send the guard run by
    record `at` ``(call, record)`` to a successor not among `facts.known`, `stop` the first
    root's where it is a constant; else the :class:`Stop` of the walk."""
    call, i = at
    trace = base.trace(call)
    pc = trace.records[i][0]
    locs, seen, succ = roots(trace, i, facts.stored)
    found = [walks(base, at, loc, facts) for loc in locs]
    if not any(f[0] for f in found):
        return [], found[0][1]
    fixed = seen(trace.records[i + 1][0] if i + 1 < len(trace.records) else RETURN)
    stop = None
    for key in dict.fromkeys(w.key for f in found for w in f[0]):
        each = [next((w for w in f[0] if w.key == key), None) for f in found]
        addr = next(w.addr for w in each if w is not None)
        if any(w is None and f[0] for w, f in zip(each, found)):
            stop = stop or Stop(
                call, pc, locs[0], TWO_BYTES, f"${addr:04X} and another"
            )
            continue
        try:
            picks = _choose(base, at, zip(each, fixed), succ, facts)
        except Unsupported as e:
            stop = stop or Stop(call, pc, locs[0], NO_DATA, f"P-Code {e}")
            continue
        if picks:
            return picks, _constant(found[0])
        why = found[0][1]
        detail = f"${addr:04X}" + (f"; {why.reason} at ${why.pc:04X}" if why else "")
        stop = stop or Stop(call, pc, addr, NO_VALUE, detail)
    return [], stop


def _choose(base, at, each, succ, facts):
    """``(key, new, branches turned)`` of the song byte or input read the roots' ``(Source or
    None, value seen)`` `each` share, sending guard `at` through `succ` to a successor not among
    `facts.known`, fewest branches before it sent the other way first."""
    valid, vals, src = np.ones(256, bool), [], None
    for w, v in each:
        got, ok = (
            (np.full(256, v, np.int64), True)
            if w is None
            else computed(base, w, facts.table)
        )
        src = src or w
        vals.append(got)
        valid &= ok
    targets = succ(vals)
    off = path(base, at, src, facts)
    new = valid & ~np.isin(targets, list(facts.known))
    picks = {}
    for v in sorted(
        np.flatnonzero(new).tolist(), key=lambda v: (off[v], abs(v - src.old))
    ):
        picks.setdefault(int(targets[v]), v)
    return [(src.key, v, int(off[v])) for v in list(picks.values())[:CHOICES]]


def guards(mem, edges, ran, stored):
    """{pc: kind} of the guards among instructions `ran` (bool [65536]) under edge keys
    `edges`: one-way conditional branches, branches and jumps whose operand play stores,
    ``JMP (ind)`` and returns to an address no ``JSR`` the edges run pushed."""
    out = {pc: "one-way" for pc in forced.gaps(edges, mem) if ran[pc]}
    pcs = np.flatnonzero(ran)
    op = mem[pcs]
    ctl = pcs[np.isin(op, forced.BRANCH)]
    out.update((int(pc), "operand") for pc in ctl if stored[(pc + 1) & 0xFFFF])
    jumps = pcs[np.isin(op, (JMP, JSR))]
    out.update(
        (int(pc), "operand")
        for pc in jumps
        if stored[(pc + 1) & 0xFFFF] or stored[(pc + 2) & 0xFFFF]
    )
    out.update((int(pc), "indirect") for pc in pcs[op == JMP_IND])
    src, dst = edges >> 16, edges & 0xFFFF
    back = (dst - 3) & 0xFFFF
    pushed = ran[src] & (mem[src] == RTS) & ~((mem[back] == JSR) & np.isin(back, src))
    out.update((int(pc), "return") for pc in np.unique(src[pushed]))
    return out


def observe(image, play, calls, code, script=()):
    """(edge keys, {pc: first call}, :func:`forced.access_keys`) of `calls` calls of play
    from `image`, its inputs `script` (as :class:`forced.Inputs` takes it); or the rule a run
    breaks: a call does not return or breaks `code` (a :class:`forced.Code`)."""
    ran = C.Calls(image, play, max_cycles=sidtrace.MAX_CYCLES)
    forced.Inputs(script).attach(ran.machine)
    return checked(ran, image, calls, code)


def checked(ran, image, calls, code):
    """:func:`observe` 's result of `ran` (a jennings ``Calls`` from `image`, not yet run)
    run to `calls` calls under `code`."""
    try:
        ran.run(calls)
    except RuntimeError:
        return "a call does not return"
    edges, at = ran.seen("edges", calls)
    edges = edges.astype(np.int64)
    why = code.fault(image, forced.instructions(edges))
    if why is not None:
        return why
    acc = ran.seen("accesses", calls)[0].astype(np.int64)
    addr, load = acc & 0xFFFF, np.isin(acc >> 16 & 7, LOADS)
    first, where = np.unique(edges >> 16, return_index=True)
    return (
        np.unique(edges),
        dict(zip(first.tolist(), at[where].tolist())),
        np.unique((acc >> 19) << 17 | (~load).astype(np.int64) << 16 | addr),
    )


def accessed(log):
    """(loaded, stored) bool [65536] of access keys `log`."""
    out = np.zeros((2, 0x10000), bool)
    out[log >> 16 & 1, log & 0xFFFF] = True
    return out[0], out[1]


#: The bases a process keeps traced, the most recently walked last.
_BASES = {}
#: The bases kept.
KEPT = 4


def attempt(task):
    """``(pc, changes, stop, targets)``: the :func:`candidates` of guard `pc` and their stop
    from its first runs in call `call` of a base, else where its walk stopped, and the load
    sites of the transfer targets walked to; a pool worker's job."""
    image, script, play, pc, call, facts = task
    key = (
        hash(image),
        hash(tuple(sorted(script.items()))),
        hash(facts.stored.tobytes()),
    )
    base = _BASES.pop(key, None) or Base(image, play, facts.stored, script)
    _BASES[key] = base
    while len(_BASES) > KEPT:
        _BASES.pop(next(iter(_BASES)))
    trace = base.trace(call)
    stop = None
    for i in [i for i, r in enumerate(trace.records) if r[0] == pc][:INSTANCES]:
        picks, why = candidates(base, (call, i), facts)
        if picks:
            return pc, picks, why, facts.targets
        stop = stop or why
    stop = stop or Stop(call, pc, "PC", NO_DATA, "not run in its call")
    return pc, [], stop, facts.targets


def _worker():
    """Set the numeric libraries' thread counts in a pool worker."""
    os.environ.update(THREADS)


def _script(changes):
    """The input script of base `changes` ``{key: (old, new)}``."""
    return {k: n for k, (_, n) in changes.items() if isinstance(k, tuple)}


def _named(key):
    """A change's key as text: an address as jennings names a location (``$addr``), a
    hardware input read ``(reg, k)`` as ``$reg#k``, its k-th read."""
    return f"${key[0]:04X}#{key[1]}" if isinstance(key, tuple) else C.location(key)


class Search:  # pylint: disable=too-many-instance-attributes
    """The bases of a tune (its song states, then each kept patched state) and what their
    unforced runs show, grown to the fixed point; each kept run ``(song state, edge keys,
    access keys)`` in `runs`."""

    def __init__(self, play, states, proofs, span):
        self.play, self.span = play, span
        self.mem = np.frombuffer(states[0], np.uint8)
        self.song = np.zeros(0x10000, bool)
        self.stored = np.zeros(0x10000, bool)
        self.origin, self.runs = list(range(len(states))), []
        for _, _, data in proofs:
            self.song |= data
        self.edges = np.unique(np.concatenate([e for e, _, _ in proofs]))
        self.bases = [(bytes(s), {}, p[1]) for s, p in zip(states, proofs)]
        self.patches, self.tried, self.stops, self.rejected = [], {}, {}, {}
        self.values, self.targets = {}, set()
        self.seconds = {"walk": 0.0, "runs": 0.0}

    def code(self):
        """bool [65536]: the bytes of the instructions the bases run."""
        ran = np.zeros(0x10000, bool)
        ran[np.unique(self.edges >> 16)] = True
        return instruction_bytes(self.mem, ran)

    def tasks(self, todo):
        """``[(base, kind, task)]``: the walks of the open guards the bases `todo` run."""
        one, code, out = forced.gaps(self.edges, self.mem), self.code(), []
        for b in todo:
            image, changes, first = self.bases[b]
            ran = np.zeros(0x10000, bool)
            ran[list(first)] = True
            for pc, kind in sorted(
                guards(self.mem, self.edges, ran, self.stored).items()
            ):
                if (kind == "one-way" and pc not in one) or self.tried.get(
                    pc, 0
                ) >= TRIES:
                    continue
                self.tried[pc] = self.tried.get(pc, 0) + 1
                known = frozenset(
                    (self.edges[self.edges >> 16 == pc] & 0xFFFF).tolist()
                )
                table = self.span & ~code & ~self.stored
                facts = Facts(self.song, code, table, self.stored, known)
                task = (image, _script(changes), self.play, pc, first[pc], facts)
                out.append((b, kind, task))
        return out

    def run(self, pool=None):
        """Walk and patch to the fixed point; `pool` an executor or None."""
        todo = list(range(len(self.bases)))
        while todo:
            tasks = self.tasks(todo)
            start, work = time.time(), [t for _, _, t in tasks]
            got = list(
                tqdm(
                    pool.map(attempt, work) if pool else map(attempt, work),
                    total=len(work),
                    desc="walk",
                    unit="guard",
                    leave=False,
                )
            )
            self.seconds["walk"] += time.time() - start
            start, todo = time.time(), []
            for (b, kind, task), (pc, picks, stop, targets) in zip(tasks, got):
                self.targets |= targets
                pushed = not (kind == "return" and stop and stop.reason == CONSTANT)
                if stop is not None and (pushed or self.mem[stop.pc] != JSR):
                    self.stops.setdefault(pc, (kind, stop))
                for key, new, off in picks:
                    self.values.setdefault(pc, []).append(
                        f"{_named(key)}=${new:02X}/{off}"
                    )
                    kept = self.patch(b, pc, (key, new), task[4] + WINDOW)
                    if kept is not None:
                        todo.append(kept)
            self.seconds["runs"] += time.time() - start

    def rule(self):
        """The :class:`forced.Code` patched runs keep to."""
        return forced.Code(
            self.span & ~self.song, forced.starts(self.edges), self.stored
        )

    def patch(self, b, pc, change, calls):
        """The index of the base kept from base `b` with `change` ``(key, new)`` made to its
        song (an address) or inputs (a read ``(register, k)``) and run `calls` calls for
        guard `pc`; None where the run is rejected or adds no edge."""
        image, changes, _ = self.bases[b]
        key, new = change
        out = bytearray(image)
        at = key[0] if isinstance(key, tuple) else key
        old = changes.get(key, (image[at], None))[0]
        changes = {**changes, key: (old, new)}
        if not isinstance(key, tuple):
            out[key] = new
        got = observe(bytes(out), self.play, calls, self.rule(), _script(changes))
        if isinstance(got, str):
            self.rejected.setdefault(pc, got)
            return None
        edges, first, acc = got
        fresh = np.setdiff1d(edges, self.edges)
        if not fresh.size:
            return None
        self.edges = np.union1d(self.edges, fresh)
        self.stored |= accessed(acc)[1]
        self.runs.append((self.origin[b], edges, acc))
        self.origin.append(self.origin[b])
        self.bases.append((bytes(out), changes, first))
        mine = sorted(changes.items(), key=lambda c: (isinstance(c[0], tuple), c[0]))
        self.patches.append(
            {
                "guard": pc,
                "changes": [[a, o, n] for a, (o, n) in mine if isinstance(a, int)],
                "inputs": [[*a, o, n] for a, (o, n) in mine if isinstance(a, tuple)],
                "calls": calls,
                "edges": int(fresh.size),
            }
        )
        return len(self.bases) - 1

    def unresolved(self):
        """[{guard, kind, reason, ...}] of the guards still open: one-way branches, and
        computed transfers no kept patch was made for, each with where its walk stopped.
        """
        one = forced.gaps(self.edges, self.mem)
        patched = {p["guard"] for p in self.patches}
        out = {}
        for pc, (kind, stop) in sorted(self.stops.items()):
            if (pc not in one) if kind == "one-way" else (pc in patched):
                continue
            out[pc] = {"guard": pc, "kind": kind, **stop.json()}
            if pc in self.rejected and stop.reason == NO_VALUE:
                out[pc].update(reason=REJECTED, detail=self.rejected[pc])
        for pc in sorted(set(one) - set(out)):
            out[pc] = {
                "guard": pc,
                "kind": "one-way",
                "reason": REJECTED if pc in self.rejected else UNFLIPPED,
                "detail": self.rejected.get(pc, " ".join(self.values.get(pc, ()))),
            }
            if self.stops.get(pc, (0, Stop(0, 0, "", "")))[1].reason == CONSTANT:
                out[pc].update(self.stops[pc][1].json())
        return [out[pc] for pc in sorted(out)]


def plain(image, play, stored, log):
    """(edge keys, {pc: first call}, song data) of :data:`PLAIN` plain calls of play from
    `image`, as :func:`forced.proven` gives them, `stored` and `log` filled as it fills them.
    Raises :class:`forced.Uncertified` where the run breaks a rule of :func:`observe`.
    """
    got = observe(image, play, PLAIN, forced.Code(np.ones(0x10000, bool)))
    if isinstance(got, str):
        raise forced.Uncertified(f"play's plain run: {got}")
    edges, first, acc = got
    log.append(acc)
    load, store = accessed(acc)
    stored |= store
    mem = np.frombuffer(image, np.uint8)
    return edges, first, load & ~store & ~instruction_bytes(mem, forced.starts(edges))


@dataclass
class Walked:  # pylint: disable=too-many-instance-attributes
    """A tune walked back: its song `states`, their `proofs` (``(edges, first, song data)``,
    from certificates or, `uncertified` saying why, from :data:`PLAIN` plain calls) and
    access keys `logs`, the bytes they store, the edge keys forcing adds per state, the
    `search`."""

    play: int
    span: np.ndarray
    states: list
    proofs: list
    logs: list
    stored: np.ndarray
    forced: list
    search: Search
    uncertified: str = None
    seconds: dict = field(default_factory=dict)
    hardware: dict = field(default_factory=dict)

    @property
    def base(self):
        """The certified edge keys of every state."""
        return np.unique(np.concatenate([e for e, _, _ in self.proofs]))

    @property
    def extra(self):
        """The edge keys forcing adds over every state."""
        return np.unique(np.concatenate([np.zeros(0, np.int64), *self.forced]))


def _proofs(play, states):
    """(proofs, access keys, stored, why, :func:`forced.hardware`) of `states`: certified,
    else from plain calls with `why` the reason."""
    stored, logs, facts = np.zeros(0x10000, bool), [], []
    try:
        proofs = [
            forced.proven(
                s, play, transliterate.VOLATILE, stored, log=logs, timing=facts
            )
            for s in states
        ]
        return proofs, logs, stored, None, forced.hardware(facts)
    except forced.Uncertified as e:
        stored, logs = np.zeros(0x10000, bool), []
        proofs = [plain(s, play, stored, logs) for s in states]
        return proofs, logs, stored, str(e), forced.hardware(error=e)


def walked(psid, jobs=1):  # pylint: disable=too-many-locals
    """The :class:`Walked` of play of `psid`: certificates, forcing, and the search run in
    `jobs` processes; a tune without a certificate is walked from its plain calls."""
    start = time.time()
    play, states = liftcheck.song_states(psid)
    load, _, _, body = sidtrace.psid_parts(psid)
    proofs, logs, stored, why, hard = _proofs(play, states)
    seconds = {"certificate": time.time() - start}
    start, span = time.time(), np.zeros(0x10000, bool)
    span[load : load + len(body)] = True
    code = span.copy()
    for _, _, data in proofs:
        code &= ~data
    extra, done = [], set()
    for image, (edges, first, _) in zip(states, proofs) if why is None else ():
        rule = forced.Code(code, None, stored)
        extra.append(forced.force(image, play, rule, (edges, first, done))[0])
    seconds["forcing"] = time.time() - start
    search = Search(play, states, proofs, span)
    search.stored |= stored
    if jobs > 1:
        with ProcessPoolExecutor(jobs, initializer=_worker) as pool:
            search.run(pool)
    else:
        search.run()
    seconds.update(search.seconds)
    out = Walked(play, span, states, proofs, logs, stored, extra, search, why)
    out.seconds, out.hardware = seconds, hard
    return out


def report(psid, jobs=1, images=None):
    """The JSON-ready report of walking play of `psid` back from its guards to its song data,
    the kept patched images saved to `images` (a .npz path) where given; only `uncertified`
    where play has neither a certificate nor a plain run."""
    try:
        w = walked(psid, jobs)
    except forced.Uncertified as e:
        return {"uncertified": str(e)}
    search, base, extra = w.search, w.base, w.extra
    if images is not None:
        images.parent.mkdir(parents=True, exist_ok=True)
        kept = [np.frombuffer(b[0], np.uint8) for b in search.bases[len(w.states) :]]
        np.savez_compressed(
            images, images=np.asarray(kept, np.uint8).reshape(-1, 0x10000)
        )
    left = search.unresolved()
    reasons = {}
    for u in left:
        reasons[u["reason"]] = reasons.get(u["reason"], 0) + 1
    every = np.union1d(search.edges, extra)
    out = {"play": w.play, "states": len(w.states), **w.hardware}
    if w.uncertified is not None:
        out["uncertified"] = w.uncertified
    return out | {
        "instructions": {
            "certificates": len(forced.instructions(base)),
            "forced": len(forced.instructions(np.union1d(base, extra))),
            "patched": len(forced.instructions(search.edges)),
            "all": len(forced.instructions(every)),
        },
        "executed": forced.instructions(every).tolist(),
        "patches": search.patches,
        "patched_edges": [
            [int(k >> 16), int(k & 0xFFFF)] for k in np.setdiff1d(search.edges, base)
        ],
        "targets": sorted(search.targets),
        "unresolved": left,
        "reasons": reasons,
        "seconds": {k: round(v, 2) for k, v in w.seconds.items()},
    }


def _hops(base, src):
    """The printed hops of :class:`Source` `src`, its byte's first."""
    out = [f"  source {_named(src.key)} = ${src.old:02X}"]
    for c, j, at, inp in src.hops:
        r = base.trace(c).records[j]
        loads = " ".join(f"${a:04X}" for a in r[2])
        out.append(f"   call {c} ${r[0]:04X} {r[1].hex()} {at} <- {inp} [{loads}]")
    return out


def explain(psid, pc):  # pylint: disable=too-many-locals
    """The printed walk of guard `pc` of `psid` from the first base running it, at the
    search's fixed point: each root, the :class:`Source` s it reaches with their hops, and
    where each value of the byte sends the guard (``!`` where a table read is not valid).
    """
    search = walked(psid).search
    search.tried.clear()
    task = next(t for _, _, t in search.tasks(range(len(search.bases))) if t[3] == pc)
    base = Base(task[0], task[2], task[5].stored, task[1])
    at = (
        task[4],
        next(i for i, r in enumerate(base.trace(task[4]).records) if r[0] == pc),
    )
    trace, facts = base.trace(at[0]), task[5]
    locs, seen, succ = roots(trace, at[1], facts.stored)
    nxt = at[1] + 1
    fixed = [
        np.full(256, v, np.int64)
        for v in seen(trace.records[nxt][0] if nxt < len(trace.records) else RETURN)
    ]
    out = [
        f"${pc:04X} call {at[0]}: known " + " ".join(f"${k:04X}" for k in facts.known)
    ]
    for k, loc in enumerate(locs):
        got, stop = walks(base, at, loc, facts)
        out.append(f" root {_named(loc) if isinstance(loc, int) else loc}: stop {stop}")
        for src in got:
            vals, ok = computed(base, src, facts.table)
            sent = succ(fixed[:k] + [vals] + fixed[k + 1 :]).tolist()
            out += _hops(base, src)
            out.append(
                "   "
                + " ".join(
                    f"{v:02X}:${t:04X}{'' if ok[v] else '!'}"
                    for v, t in enumerate(sent)
                    if v == 0 or t != sent[v - 1] or ok[v] != ok[v - 1]
                )
            )
    return out


def main(argv=None):
    """Command line entry."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    ap.add_argument("psid", type=pathlib.Path, nargs="+")
    ap.add_argument("--json", type=pathlib.Path)
    ap.add_argument("--images", type=pathlib.Path, help="directory for patched images")
    ap.add_argument("--jobs", type=int, default=len(os.sched_getaffinity(0)))
    ap.add_argument("--hops", type=lambda v: int(v, 0), help="print one guard's walk")
    args = ap.parse_args(argv)
    if args.hops is not None:
        for p in args.psid:
            print("\n".join(explain(p.read_bytes(), args.hops)))
        return 0
    out = {}
    for p in args.psid:
        npz = None if args.images is None else args.images / f"{p.stem}.npz"
        out[str(p)] = report(p.read_bytes(), max(1, args.jobs), npz)
    if args.json:
        args.json.write_text(json.dumps(out, indent=1), "utf-8")
    for name, r in out.items():
        if forced.says_uncertified(name, r) and "instructions" not in r:
            continue
        n, s = r["instructions"], r["seconds"]
        why = ", ".join(f"{v} {k}" for k, v in sorted(r["reasons"].items()))
        print(
            f"{pathlib.Path(name).stem}: instructions {n['certificates']} certified, "
            f"{n['forced']} forced, {n['patched']} patched, {n['all']} all; "
            f"{len(r['patches'])} patches; {len(r['unresolved'])} unresolved"
            f"{' (' + why + ')' if why else ''}; seconds "
            + " ".join(f"{k} {v}" for k, v in s.items())
        )
        for u in r["unresolved"]:
            hop = f" at ${u['pc']:04X} {u['loc']} call {u['call']}" if "pc" in u else ""
            print(f"  ${u['guard']:04X} {u['kind']}{hop}: {u['reason']} {u['detail']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
