#!/usr/bin/env python3
"""Play's accesses and edges from a closure of its units' situations, with no joint orbit.

Each unit of awhbitahl's seeded composition is closed alone over its own phase; a link's
values at a phase are those of the calls congruent to it by the periods' gcd.
"""

# pylint: disable=protected-access
import argparse
import itertools
import math
import pathlib
import time
from dataclasses import dataclass, field

import numpy as np
from awhbitahl import certificate
from awhbitahl import components as C
from awhbitahl import compose as K
from awhbitahl import memo
from awhbitahl import segments as S
from awhbitahl.native import REG
from jennings.devices.mpu6502 import HOME
from sidtrace import psid_parts
from tqdm import tqdm
from transliterate import song_states

#: The played calls the cells' periods are found in.
WINDOW = 200_000
#: The values a period candidate must repeat before it is compared whole.
PROBE = 64
#: The runs of one set of link sites perturbed before the set is taken as needing no bit.
TRIALS = 16
#: The most calls run segment by segment for each cell's values at each segment's start.
SAMPLE = 700_000
_RTS = 0x60
_BRK = 0x00
#: Where the runner's stubs go: one ends a run at the cut, one starts a run inside a call.
HALT = 0xFF00
STUB = 0xFF10


def cycle_of(x):
    """`(preperiod, period)` of the 1-D array `x`, its period that of its later half, else
    None."""
    half = len(x) // 2
    p = period_of(x[half:])
    if p is None:
        return None
    odd = np.flatnonzero(x[:-p] != x[p:])
    mu = int(odd[-1]) + 1 if len(odd) else 0
    return (mu, p) if mu <= half else None


def period_of(x):
    """The least period of the 1-D array `x` that repeats at least twice in it, else None."""
    half = len(x) // 2
    probe = min(PROBE, half)
    cand = np.flatnonzero(x[1 : half + 1] == x[0]) + 1
    for k in range(1, probe):
        cand = cand[x[cand + k] == x[k]]
    for p in cand.tolist():
        if np.array_equal(x[:-p], x[p:]):
            return p
    return None


def _flags(regs):
    """The status byte of 16 registers by ``PcodeVM`` index."""
    c, z, i, d, b, v, n = regs[8:15]
    return c | z << 1 | i << 2 | d << 3 | b << 4 | 0x20 | v << 6 | n << 7


class Runner:  # pylint: disable=too-many-instance-attributes
    """Play's segments run one at a time on a machine: from the memory as it is
    (`step`), or from `base` with cells set (`run`)."""

    def __init__(self, base, play, cut, segs, max_cycles=C.MAX_CYCLES):
        self.base = np.frombuffer(bytes(base), np.uint8)
        self.m = C.machine(bytes(base))
        self.ram = np.frombuffer(self.m.memory, np.uint8)
        self.play, self.cut, self.segs, self.max_cycles = play, cut, segs, max_cycles
        self.opcode = int(self.base[cut])
        self.top = segs[0][3][3]
        self.runs = 0

    def _enter(self, seg):
        """Run segment `seg`'s first instruction; the PC of a stub that puts back its stack
        and registers and goes on from the next one."""
        start, _, _, regs, stack = self.segs[seg]
        m, ram = self.m, self.ram
        for at, v in stack:
            ram[at] = v
        m.sp, m.pc = regs[3], start
        m.step()
        code = []
        for at in range(0x100 + self.top - 2, 0x100 + regs[3], -1):
            code += [0xA9, int(ram[at]), 0x48]
        code += [0xA9, m.p, 0x48, 0xA9, m.a, 0x28, 0x4C, m.pc & 0xFF, m.pc >> 8]
        ram[STUB : STUB + len(code)] = code
        return m.pc

    def step(self, seg):
        """`(accesses, edges, ended)` of segment `seg` run from the machine's memory: uint64
        keys, but for the accesses of the cut's own instruction; `ended` whether it returned
        instead of arriving at the cut."""
        start, first, _, regs, _ = self.segs[seg]
        m, ram = self.m, self.ram
        self.runs += 1
        m.a, m.x, m.y, m.p = regs[0], regs[1], regs[2], _flags(regs)
        after = None if first else self._enter(seg)
        m.sp = self.top
        ram[self.cut] = _BRK
        ram[HALT : HALT + 3] = (0xA2, self.top - 2, 0x9A)
        ram[HALT + 3] = _RTS
        ram[0xFFFE], ram[0xFFFF] = HALT & 0xFF, HALT >> 8
        tr, log = m.run_to_rts_accesses(start if first else STUB, m.a, self.max_cycles)
        ram[self.cut] = self.opcode
        if m.jammed or m.pc != HOME:
            raise RuntimeError(f"segment {seg} does not end")
        pcs = np.asarray(tr.pc, np.uint64)
        log = np.asarray(log, np.uint64)
        at = log >> np.uint64(17)
        log = log[(at != np.uint64(self.cut)) & (at < np.uint64(HALT))]
        edges = pcs[:-1] << np.uint64(16) | pcs[1:]
        edges = edges[(pcs[:-1] < np.uint64(HALT)) & (pcs[1:] < np.uint64(HALT))]
        if after is not None:
            edges = np.append(edges, np.uint64(start << 16 | after))
        return log, edges, not (pcs == np.uint64(HALT)).any()

    def run(self, seg, at, values):
        """`step` of `seg` from `base` with the addresses `at` set to `values`."""
        self.ram[:] = self.base
        self.ram[at] = values
        return self.step(seg)


class Facts:
    """Access and edge keys gathered, unique."""

    def __init__(self):
        self.parts, self.size = ([], []), 0
        self.merged = (np.zeros(0, np.uint64), np.zeros(0, np.uint64))

    def add(self, accesses, edges):
        """Add one run's keys."""
        self.parts[0].append(accesses)
        self.parts[1].append(edges)
        self.size += len(accesses) + len(edges)
        if self.size > 1 << 22:
            self.merge()

    def merge(self):
        """`(accesses, edges)` so far, each ascending."""
        self.merged = tuple(
            np.unique(np.concatenate([m, *p])) for m, p in zip(self.merged, self.parts)
        )
        self.parts, self.size = ([], []), 0
        return self.merged


@dataclass
class Setup:  # pylint: disable=too-many-instance-attributes
    """A song's play cut into segments, and a window of its calls after `lead`."""

    play: int
    start: object
    after: object
    lead: int
    run: K._Run
    masks: dict
    cells: list
    rows: np.ndarray


def setup(psid, song=0, window=WINDOW):
    """The :class:`Setup` of 0-based `song` of `psid` over `window` played calls."""
    _, _, play, _ = psid_parts(psid)
    state = C.machine(song_states(psid, [song])[0].memory)
    run, lead, _, _, trace, m = K._setup(state, play, 0, C.MAX_CYCLES, ())
    feed = [
        sorted({int(c) for s, c in trace.feed[:, :2].tolist() if s == k and c < REG})
        for k in range(len(run.segs))
    ]
    real = K._seed(K._core(), run, m)
    masks, _ = K._grown(real, feed, run.writable, ())
    wide = S.cut(C.machine(m), play, window, (run.cut,))
    if wide.odd is not None:
        raise RuntimeError(f"a call of the window is cut otherwise: {wide.odd!r}")
    stored = {int(c) for c in wide.stores[:, 1].tolist()}
    cells = sorted(
        c for c in stored if c < 0xD000 or 0xE000 <= c < HALT if not 0x100 <= c < 0x200
    )
    rows = C.trajectory(C.machine(m), play, cells, window)
    return Setup(play, state, m, lead, run, masks, cells, rows)


@dataclass
class Sample:
    """Calls from call `first` after the lead run segment by segment: `rows[segment, call,
    cell]` at each segment's start, `stored[segment, cell]` where the segment changed the
    cell, and `per[segment, cell]` the cell's period there (0: none)."""

    first: int
    rows: np.ndarray
    stored: np.ndarray
    per: np.ndarray


def sample(su, first, calls):
    """The :class:`Sample` of `calls` calls of `su` from call `first`."""
    m = C.machine(su.after)
    if first:
        m.trajectory(su.play, 0, C.MAX_CYCLES, first, [su.play], None)
    r = Runner(bytes(m.memory), su.play, su.run.cut, su.run.segs)
    n, cells = len(su.run.segs), np.array(su.cells, np.int64)
    rows = np.empty((n, calls + 1, len(cells)), np.uint8)
    for t in tqdm(range(calls + 1), desc="sample", unit="call", leave=False):
        for s in range(n):
            rows[s, t] = r.ram[cells]
            r.step(s)
    stored = np.zeros((n, len(cells)), bool)
    for s in range(n - 1):
        stored[s] = (rows[s] != rows[s + 1]).any(axis=0)
    stored[n - 1] = (rows[n - 1, :-1] != rows[0, 1:]).any(axis=0)
    per = np.zeros((n, len(cells)), np.int64)
    mask = np.array([su.masks.get(c, 0xFF) for c in su.cells], np.uint8)
    for s in tqdm(range(n), desc="periods", unit="segment", leave=False):
        for j in range(len(cells)):
            got = cycle_of(rows[s, :, j] & mask[j])
            if got is not None and got[0] == 0:
                per[s, j] = got[1]
    return Sample(first, rows, stored, per)


@dataclass
class Unit:  # pylint: disable=too-many-instance-attributes
    """One segment's closure: its phase's `period`, the addresses its phase sets (`at`,
    their values per phase in `table`), the `loose` cells only it stores that are no phase,
    the `foreign` cells of another period, and the `chain` cells of no period others store.
    """

    seg: int
    period: int
    at: np.ndarray
    table: np.ndarray
    core: np.ndarray
    core_mask: np.ndarray
    loose: np.ndarray
    loose_mask: np.ndarray
    loose_start: bytes
    foreign: list
    chain: np.ndarray
    spread: int
    stats: dict = field(default_factory=dict)
    nodes: set = field(default_factory=set, repr=False)


def cycles(su):
    """`{cell: (preperiod, period)}` of the cells of `su` whose values, under their masks,
    come to repeat in the window."""
    out = {}
    for j, c in enumerate(tqdm(su.cells, desc="periods", unit="cell", leave=False)):
        got = cycle_of(su.rows[:, j] & np.uint8(su.masks.get(c, 0xFF)))
        if got is not None:
            out[c] = got
    return out


def unit_of(su, sm, seg):  # pylint: disable=too-many-locals
    """The :class:`Unit` of segment `seg` by the :class:`Sample` `sm`."""
    tabled, core, loose, chain = [], [], [], []
    for j, c in enumerate(su.cells):
        mask, p = su.masks.get(c, 0), int(sm.per[seg, j])
        only = sm.stored[seg, j] and sm.stored[:, j].sum() == 1
        if p:
            tabled.append((j, p))
            if mask and only:
                core.append(j)
        elif mask and only:
            loose.append(j)
        elif mask:
            chain.append(j)
    lam = math.lcm(1, *(int(sm.per[seg, j]) for j in core))
    fold = [(j, p) for j, p in tabled if lam % p == 0]
    phase = np.arange(lam)
    table = np.empty((lam, len(fold)), np.uint8)
    for k, (j, p) in enumerate(fold):
        table[:, k] = sm.rows[seg, phase % p, j]
    cols = [j for j, _ in fold]
    foreign = [(su.cells[j], p, j) for j, p in tabled if lam % p]
    spread = math.lcm(1, *(p // math.gcd(lam, p) for _, p, _ in foreign))
    loose_mask = np.array([su.masks[su.cells[j]] for j in loose], np.uint8)
    return Unit(
        seg,
        lam,
        np.array([su.cells[j] for j in cols], np.int64),
        table,
        np.array([cols.index(j) for j in core], np.int64),
        np.array([su.masks[su.cells[j]] for j in core], np.uint8),
        np.array([su.cells[j] for j in loose], np.int64),
        loose_mask,
        (sm.rows[seg, 0, loose] & loose_mask).tobytes(),
        foreign,
        np.array([su.cells[j] for j in chain], np.int64),
        spread,
    )


def link_values(sm, unit, phase, cells):
    """The distinct tuples of values the foreign `cells` (indices into `unit.foreign`) hold
    together at the calls whose phase of `unit` is `phase`."""
    k = np.arange(unit.spread, dtype=np.int64) * unit.period + phase
    cols = [
        sm.rows[unit.seg, k % unit.foreign[j][1], unit.foreign[j][2]] for j in cells
    ]
    return np.unique(np.stack(cols, axis=1), axis=0)


class Closure:  # pylint: disable=too-many-instance-attributes
    """The situations of one unit run to a closed set, their keys added to `facts`; `held`
    the values each chain cell has been left with, by any unit."""

    def __init__(
        self, sm, unit, runner, facts, held
    ):  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self.sm, self.unit, self.runner, self.facts, self.held = (
            sm,
            unit,
            runner,
            facts,
            held,
        )
        self.where = {c: j for j, (c, _, _) in enumerate(unit.foreign)}
        self.fat = np.array([c for c, _, _ in unit.foreign], np.int64)
        self.cwhere = {c: j for j, c in enumerate(unit.chain.tolist())}
        self.hat = np.array(sorted(held), np.int64)
        self.trials, self.blind, self.needed = {}, set(), set()
        self.last = len(runner.segs) - 1
        self.drift = self.runs = 0
        start = (0, unit.loose_start)
        self.seen, self.todo, self.reads = {start}, [start], {}

    def _run(self, phase, loose, link, chain):  # pylint: disable=too-many-locals
        """`(outcome, next loose, foreign cells read, their sites, chain cells read)` of the
        situation."""
        u, r = self.unit, self.runner
        r.ram[:] = r.base
        r.ram[u.at] = u.table[phase]
        r.ram[u.loose] = np.frombuffer(loose, np.uint8)
        r.ram[self.fat] = link
        r.ram[u.chain] = chain
        acc, edges, ended = r.step(u.seg)
        self.runs += 1
        if ended != (u.seg == self.last):
            raise RuntimeError(f"segment {u.seg} ends otherwise at phase {phase}")
        self.facts.add(acc, edges)
        after = (r.ram[u.loose] & u.loose_mask).tobytes()
        nxt = u.table[(phase + 1) % u.period]
        self.drift += int(((r.ram[u.at[u.core]] ^ nxt[u.core]) & u.core_mask).any())
        at = (acc & np.uint64(0xFFFF)).astype(np.int64)
        load = acc & np.uint64(1 << 16) == 0
        hit = load & np.isin(at, self.fat)
        fread = sorted({self.where[a] for a in at[hit].tolist()})
        sites = frozenset((acc[hit] >> np.uint64(17)).tolist())
        cread = set()
        if len(u.chain):
            mine = np.flatnonzero(np.isin(at, u.chain))
            cells, first = np.unique(at[mine], return_index=True)
            pairs = zip(cells.tolist(), first.tolist())
            cread = {self.cwhere[c] for c, k in pairs if load[mine[k]]}
        for c in set(at[~load & np.isin(at, self.hat)].tolist()):
            self.held[c].add(int(r.ram[c]))
        outcome = (np.unique(acc).tobytes(), np.unique(edges).tobytes(), after)
        return outcome, after, fread, sites, cread

    def _first_link(self, phase):
        """The foreign cells' values at the first call of `phase`."""
        rows = self.sm.rows[self.unit.seg]
        return np.array([rows[phase % p, j] for _, p, j in self.unit.foreign], np.uint8)

    def step(self, phase, loose, chain):
        """`(next loose values, chain cells read)` of the situations at `phase` with
        `loose` and the chain cells' values `chain`."""
        link = self._first_link(phase)
        outcome, after, read, sites, cread = self._run(phase, loose, link, chain)
        out = {after}
        if not read or sites in self.blind:
            return out, cread
        outcomes, done = {outcome}, {tuple(link[read].tolist())}
        more = True
        while more:
            more = False
            for row in link_values(self.sm, self.unit, phase, read).tolist():
                if tuple(row) in done:
                    continue
                done.add(tuple(row))
                link[read] = row
                o, after, again, _, also = self._run(phase, loose, link, chain)
                outcomes.add(o)
                out.add(after)
                cread |= also
                if set(again) - set(read):
                    read, more = sorted(set(read) | set(again)), True
                    done = {tuple(link[read].tolist())}
                    break
        if len(outcomes) > 1:
            self.needed.add(sites)
        elif sites not in self.needed:
            self.trials[sites] = self.trials.get(sites, 0) + 1
            if self.trials[sites] >= TRIALS:
                self.blind.add(sites)
        return out, cread

    def _held(self, cells):
        """The values held for each of the chain `cells` (indices), ascending."""
        chain = self.unit.chain.tolist()
        return [sorted(self.held[chain[j]]) for j in cells]

    def expand(self, node):
        """The next values of the loose cells from `node`, over every value held for the
        chain cells its runs read."""
        phase, loose = node
        rec = self.reads.setdefault(node, [[], set(), 0])
        chain = np.array(
            [min(self.held[c]) for c in self.unit.chain.tolist()], np.uint8
        )
        out, grew = set(), True
        while grew:
            grew = False
            for combo in itertools.product(*self._held(rec[0])):
                if (tuple(rec[0]), combo) in rec[1]:
                    continue
                rec[1].add((tuple(rec[0]), combo))
                chain[rec[0]] = combo
                afters, cread = self.step(phase, loose, chain)
                out |= afters
                if cread - set(rec[0]):
                    rec[0], grew = sorted(set(rec[0]) | cread), True
                    break
        rec[2] = sum(len(v) for v in self._held(rec[0]))
        return out

    def close(self):
        """Run every situation reachable from the unit's first, and again those whose chain
        cells hold values they have not run with; whether every phase is reached."""
        u = self.unit
        for node, rec in self.reads.items():
            if rec[0] and rec[2] != sum(len(v) for v in self._held(rec[0])):
                self.todo.append(node)
        progress = tqdm(desc=f"segment {u.seg}", unit="node", leave=False)
        while self.todo:
            node = self.todo.pop()
            progress.update()
            for after in self.expand(node):
                nxt = ((node[0] + 1) % u.period, after)
                if nxt not in self.seen:
                    self.seen.add(nxt)
                    self.todo.append(nxt)
        progress.close()
        u.nodes = self.seen
        u.stats = {
            "period": u.period,
            "spread": u.spread,
            "nodes": len(self.seen),
            "runs": self.runs,
            "needed": sorted(sorted(f"${p:04X}" for p in s) for s in self.needed),
            "blind": len(self.blind),
            "chain": {f"${c:04X}": len(self.held[c]) for c in u.chain.tolist()},
            "drift": self.drift,
        }
        return len({p for p, _ in self.seen}) == u.period


def played(state, play, calls):
    """`(accesses, edges)` uint64 keys of the first `calls` calls of `play` from `state`."""
    kw = {"acc": 0, "max_cycles": C.MAX_CYCLES, "remap": None}
    acc, edges = memo.calls_seen(C.machine(state), play, kw, (), calls)
    return np.asarray(acc, np.uint64), np.asarray(edges, np.uint64)


def close(su, most=SAMPLE):
    """`((accesses, edges), units, sample)` of `su`: the calls before every cell's period
    starts run whole, a sample of at most `most` calls from there run segment by segment,
    then every segment's unit closed, again while the chain cells take new values."""
    found = cycles(su)
    tail = max((mu for mu, _ in found.values()), default=0)
    longest = max((p for _, p in found.values()), default=1)
    sm = sample(su, tail, min(most, 4 * longest + PROBE))
    facts = Facts()
    facts.add(*played(su.start, su.play, su.lead + tail + 1))
    runner = Runner(su.run.ram, su.play, su.run.cut, su.run.segs)
    units = [unit_of(su, sm, s) for s in range(len(su.run.segs))]
    held = {}
    for u in units:
        for c in u.chain.tolist():
            held.setdefault(c, {int(sm.rows[u.seg, 0, su.cells.index(c)])})
    closures = [Closure(sm, u, runner, facts, held) for u in units]
    rounds, size = 0, -1
    while size != sum(len(v) for v in held.values()):
        size = sum(len(v) for v in held.values())
        rounds += 1
        for cl in closures:
            if not cl.close():
                raise RuntimeError(
                    f"segment {cl.unit.seg}'s unit leaves phases unreached"
                )
    units[0].stats["rounds"] = rounds
    return facts.merge(), units, sm


def visited(su, unit, calls, first):
    """The nodes of `unit` (phase, loose cells under their masks) that `calls` played calls
    of `su` from call `first` pass through."""
    rows = C.trajectory(
        C.machine(su.after), su.play, unit.loose.tolist(), first + calls
    )
    rows = rows[first:] & unit.loose_mask
    phases = np.arange(len(rows), dtype=np.int64) % unit.period
    out = set()
    for k in np.unique(np.column_stack([phases, rows]), axis=0).tolist():
        out.add((k[0], bytes(k[1:])))
    return out


def replay(su, calls):
    """Whether `calls` calls of `su` run segment by segment leave the window's rows, and
    their `(accesses, edges)` beside those of the calls run whole."""
    r = Runner(su.run.ram, su.play, su.run.cut, su.run.segs)
    whole, got, want = C.machine(su.after), Facts(), Facts()
    ok = True
    for t in tqdm(range(calls), desc="replay", leave=False):
        for s in range(len(su.run.segs)):
            a, e, ended = r.step(s)
            got.add(a, e)
            if ended != (s == len(su.run.segs) - 1):
                ok = False
        tr, log = whole.run_to_rts_accesses(su.play, 0, C.MAX_CYCLES)
        p = np.asarray(tr.pc, np.uint64)
        want.add(np.asarray(log, np.uint64), p[:-1] << np.uint64(16) | p[1:])
        ok = ok and np.array_equal(r.ram[su.cells], su.rows[t + 1])
    return ok, got.merge(), want.merge()


def keys_of(cert):
    """`(accesses, edges)` uint64 keys of a certificate."""
    a = certificate._access_keys(cert.accesses).astype(np.uint64)
    e = certificate._edge_keys(cert.edges).astype(np.uint64)
    return a, e


def report(got, want):
    """Print the keys of `got` missing from `want` and beyond it; whether there are none."""
    same = True
    for name, g, w in zip(("accesses", "edges"), got, want):
        missing, extra = np.setdiff1d(w, g), np.setdiff1d(g, w)
        same = same and missing.size == 0 and extra.size == 0
        print(f"  {name}: {len(w)}, missing {len(missing)}, extra {len(extra)}")
        for label, keys in (("missing", missing), ("extra", extra)):
            if len(keys):
                print("   ", label, [hex(int(k)) for k in keys[:12]])
    return same


def main(argv=None):
    """Run the command line."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psid", type=pathlib.Path)
    ap.add_argument("--song", type=int, default=0)
    ap.add_argument("--window", type=int, default=WINDOW)
    ap.add_argument(
        "--replay", type=int, default=0, help="check the segment runner on calls"
    )
    ap.add_argument(
        "--orbit", type=int, default=0, help="compare nodes with played calls"
    )
    ap.add_argument(
        "--play", type=int, default=0, help="compare with these played calls'"
    )
    ap.add_argument(
        "--truth", action="store_true", help="compare with the composed orbit's"
    )
    args = ap.parse_args(argv)
    psid = args.psid.read_bytes()
    t0 = time.perf_counter()
    su = setup(psid, args.song, args.window)
    print(
        f"setup {time.perf_counter() - t0:.1f}s: cut ${su.run.cut:04X}, lead {su.lead},",
        f"{len(su.run.segs)} segments, {len(su.cells)} cells",
    )
    if args.replay:
        ok, got, want = replay(su, args.replay)
        print("rows alike", ok, "facts alike", report(got, want))
        return 0
    t0 = time.perf_counter()
    got, units, sm = close(su)
    tail = sm.first
    print(f"closure {time.perf_counter() - t0:.1f}s, tail {tail}")
    for u in units:
        print(f"  segment {u.seg}: {u.stats}")
        print("    loose", [f"${c:04X}" for c in u.loose.tolist()])
        print("    foreign periods", sorted({p for _, p, _ in u.foreign}))
    runs = sum(u.stats["runs"] for u in units)
    sampled = (sm.rows.shape[1]) * sm.rows.shape[0]
    print(
        f"segment runs: closure {runs}, sample {sampled}; whole calls {su.lead + tail + 1}"
    )
    same = True
    for u in units:
        if args.orbit and len(u.loose):
            real = visited(su, u, args.orbit, tail)
            print(
                f"  segment {u.seg} nodes against {args.orbit} played calls:",
                f"unvisited {len(u.nodes - real)}, unreached {len(real - u.nodes)}",
            )
            same = same and u.nodes == real
    if args.play:
        t0 = time.perf_counter()
        want = played(su.start, su.play, args.play)
        print(f"played {args.play} calls {time.perf_counter() - t0:.1f}s")
        same = report(got, want) and same
    if args.truth:
        t0 = time.perf_counter()
        cert = certificate.by_composition(C.machine(su.start), su.play)
        print(f"composition {time.perf_counter() - t0:.1f}s: period {cert.period}")
        same = report(got, keys_of(cert)) and same
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
