"""Value-flow graph of a PSID's play straight from the 6502, for tools/flowsegment.py.

Cells are the persistent locations of awhbitahl's components over the calls of play's scope
(tools/runscope.py), song
nodes the constant tables its loads read, SID nodes the registers it writes; edges are explicit
data dependence, load/store site taint and branch site taint into what the branches gate.
"""

import argparse
import json
import math
import pathlib
import sys
from collections import Counter
from dataclasses import dataclass

import networkx as nx
import numpy as np
from awhbitahl import components as C
from awhbitahl import memo
from cloudchaymber import isa
from tqdm import tqdm

import flowgraph
import flowsegment
import runscope
import sidtrace

LIMIT = 1 << 20
SID = range(0xD400, 0xD419)
WRITE = 1 << 16
CHUNK = 256


@dataclass(frozen=True)
class Cycles:
    """The first repeats over a trajectory: `closures`, closure index to ``(preperiod,
    period)``, and `feed`, the feed set's; None for one that does not repeat or does not
    keep its period to the trajectory's end."""

    closures: dict
    feed: object


@dataclass(frozen=True)
class Orbit:  # pylint: disable=too-many-instance-attributes
    """What :func:`observe` saw of a tune's play.

    Attributes:
        comps: awhbitahl's ``Components`` learned over the calls.
        flows: its explicit ``Flows`` over the same calls.
        written: the memory some call writes.
        calls: the calls observed.
        scope: the scope held (``runscope.Held.json``).
        repeated: whether the whole state repeats within the calls; None where the scope is
            a count of calls, which claims nothing past them.
        accesses: ``pc << 17 | write << 16 | address`` of each distinct data access.
        bases: ``{pc: bases}`` of each load (``run_to_rts_accesses(bases=True)``).
        rows: uint8 ``[calls, persistent]`` trajectory of the persistent locations.
        cycles: :class:`Cycles` of the closures and the feed set on ``rows``.
        ram: the RAM play is first called on.
    """

    comps: object
    flows: object
    written: frozenset
    calls: int
    scope: dict
    repeated: object
    accesses: np.ndarray
    bases: dict
    rows: np.ndarray
    cycles: object
    ram: bytes


def accesses(state, play, calls):
    """``(keys, bases)``: the distinct data access keys of ``calls`` calls of ``play`` and
    ``{pc: bases}`` of its loads."""
    m = C.machine(state)
    seen, chunk = np.zeros(0, np.uint64), []
    for t in tqdm(range(calls), desc="accesses", unit="call", mininterval=1):
        _trace, log, based = m.run_to_rts_accesses(play, 0, C.MAX_CYCLES, bases=True)
        key = np.frombuffer(log, np.uint64) << np.uint64(16)
        chunk.append(np.unique(key | np.frombuffer(based, np.uint16)))
        if len(chunk) == CHUNK or t == calls - 1:
            seen = np.union1d(seen, np.concatenate(chunk))
            chunk = []
    keys = np.unique(seen >> np.uint64(16))
    bases = {}
    for k in seen[(seen & np.uint64(WRITE << 16)) == 0].tolist():
        bases.setdefault(k >> 33, set()).add(k & 0xFFFF)
    return keys, bases


def repeat(state, play, limit):
    """The calls of ``play`` from ``state`` to the first repeat of its whole state (all
    memory and the registers a call hands the next); None where it stays open within
    ``limit`` calls."""
    end, n, _acc, _edges, _ = memo.orbit(
        C.machine(state), play, 0, C.MAX_CYCLES, limit, cells=memo.state_cells()
    )
    return int(n) if end == "closed" else None


def observe(data, song=None, limit=LIMIT, scope=None):
    """:class:`Orbit` of 0-based ``song`` (default the start song) of PSID ``data`` booted on
    the reference machine (``sidtrace.boot``) over the calls of ``scope`` (a
    :class:`runscope.Asked`): the song's length or a count given, else the calls to the
    whole state's repeat, ``limit`` where it stays open."""
    mpu, _mem, play = sidtrace.boot(data, song)
    song = sidtrace.default_song(data) if song is None else song
    held = runscope.held(scope, [(data, song)])
    closed = None if held.calls else repeat(mpu, play, limit)
    calls = held.calls[0] if held.calls else closed or limit
    comps = C.learn(mpu, play, calls, exclude=(C.STACK, sidtrace.IO))
    flows = C.explicit(mpu, play, calls)
    _cd, written = C.control(mpu, play, calls)
    keys, bases = accesses(mpu, play, calls)
    rows, cyc = trajectory(mpu, play, comps, calls, calls if held.calls else limit)
    return Orbit(
        comps,
        flows,
        frozenset(written),
        calls,
        held.json(),
        None if held.calls else closed is not None,
        keys,
        bases,
        rows,
        cyc,
        bytes(mpu.memory),
    )


def first_repeat(sub):
    """``(preperiod, period)`` of the first row of ``sub`` equal to an earlier one, where
    the rows keep that period to the end; None where no row repeats or they do not."""
    if not sub.shape[1]:
        return 0, 1
    _, first, inverse = np.unique(sub, axis=0, return_index=True, return_inverse=True)
    earlier = first[inverse.ravel()]
    again = np.flatnonzero(earlier < np.arange(len(sub)))
    if not again.size:
        return None
    mu, lam = int(earlier[again[0]]), int(again[0] - earlier[again[0]])
    return (mu, lam) if (sub[mu + lam :] == sub[mu:-lam]).all() else None


def measure(rows, comps):
    """:class:`Cycles` of ``comps`` on ``rows`` (a column per persistent location), each
    column's bits outside its location's mask aside."""
    rows = C.masked(np.asarray(rows, np.uint8), comps.persistent, comps.masks)
    col = {c: i for i, c in enumerate(comps.persistent)}

    def of(cells):
        return first_repeat(rows[:, sorted(col[c] for c in cells)])

    closures = {i: of(cells) for i, cells in enumerate(comps.closures)}
    return Cycles(closures, of(comps.feed))


def trajectory(state, play, comps, start, limit):
    """``(rows, cycles)``: a trajectory of the persistent locations long enough for each
    closure's cycle to repeat twice, grown from ``start`` up to ``limit`` calls."""
    n = min(start, limit)
    while True:
        rows = C.trajectory(state, play, comps.persistent, n)
        cyc = measure(rows, comps)
        need = max(
            (mu + 2 * lam for mu, lam in filter(None, cyc.closures.values())), default=0
        )
        if n >= limit or (need <= n and None not in cyc.closures.values()):
            return rows, cyc
        n = min(limit, max(4 * n, need))


def _song_name(orbit, pc):
    """A table read at ``pc`` by its one base (``$hhhh[]``), else through a pointer: the
    zero-page operand of ``(zp),Y`` or ``(zp,X)`` at ``pc`` (``($zz)@$pppp``), a patched
    operand by its address (``($hhhh)[]``)."""
    bases = orbit.bases.get(pc, ())
    if len(bases) == 1:
        return f"${next(iter(bases)):04X}[]"
    if isa.mode(orbit.ram[pc]) in ("indy", "indx"):
        return f"(${orbit.ram[pc + 1]:02X})@${pc:04X}"
    return f"(${pc + 1:04X})[]"


def graph(orbit):  # pylint: disable=too-many-locals
    """``networkx.MultiDiGraph`` of ``orbit`` with flowgraph's node and edge kinds; each edge's
    ``witness`` holds the taints backing it: a jennings site key, or ``(map, location)`` of
    the explicit ``deps``, ``stored``, ``addressed`` or ``gated`` it is in.
    """
    persistent = set(orbit.comps.persistent)
    flows, sites = orbit.flows, orbit.flows.sites
    keys = orbit.accesses
    pcs = (keys >> np.uint64(17)).astype(int).tolist()
    addrs = (keys & np.uint64(0xFFFF)).astype(int).tolist()
    writes = ((keys & np.uint64(WRITE)) != 0).tolist()
    accs = list(zip(pcs, addrs, writes))
    song = {
        pc: _song_name(orbit, pc)
        for pc in sorted({p for p, a, w in accs if not w and a not in orbit.written})
    }

    def node(loc):
        if loc in persistent:
            return C.location(loc)
        if loc >= C.CONST and loc - C.CONST in song:
            return song[loc - C.CONST]
        return None

    witness, kinds = {}, {}

    def link(srcs, dst, kind, why):
        for s in srcs:
            u = node(s)
            if u is not None:
                witness.setdefault((u, dst, kind), set()).add(why)

    for loc in persistent:
        n = C.location(loc)
        kinds[n] = "cell"
        link(orbit.flows.deps.get(loc, ()), n, "value", ("deps", loc))
    for pc, a, w in accs:
        dst = C.location(a) if a in persistent else song.get(pc)
        if not w and dst is not None:
            kinds.setdefault(dst, "song")
            link(sites.get((pc, C.LOAD), ()), dst, "address", (pc, C.LOAD))
    for loc in sorted(set(flows.stored) | set(flows.addressed) | set(flows.gated)):
        if loc in SID:
            dst = f"SID+${loc - SID.start:02X}"
            kinds[dst] = "sid"
            link(flows.stored.get(loc, ()), dst, "value", ("stored", loc))
        elif loc in persistent:
            dst = C.location(loc)
        else:
            continue
        link(flows.addressed.get(loc, ()), dst, "address", ("addressed", loc))
        link(flows.gated.get(loc, ()), dst, "control", ("gated", loc))
    return multigraph(kinds, sorted(witness.items()))


def multigraph(kinds, edges):
    """``networkx.MultiDiGraph`` of nodes ``kinds`` ``{node: kind}`` and edges
    ``[((u, v, kind), witnesses)]``, each keyed and kinded by ``kind``, weighted by its
    witnesses' count."""
    g = nx.MultiDiGraph()
    for n, k in kinds.items():
        g.add_node(n, kind=k)
    for (u, v, k), why in edges:
        g.add_edge(u, v, key=k, kind=k, weight=len(why), witness=sorted(why, key=str))
    return g


def registers(orbit):
    """The node names of the persistent registers."""
    return [C.location(loc) for loc in orbit.comps.persistent if loc >= C.REG]


def projection(sub, mu, lam):
    """``(preperiod, period)`` of the rows of ``sub``, periodic with ``lam`` from ``mu``;
    None where they are not."""
    period = next(
        (
            p
            for p in range(1, lam + 1)
            if lam % p == 0 and (sub[mu + p : mu + lam + p] == sub[mu : mu + lam]).all()
        ),
        None,
    )
    if period is None:
        return None
    bad = np.flatnonzero((sub[period : mu + period] != sub[:mu]).any(axis=1))
    return (int(bad[-1]) + 1 if bad.size else 0), period


def cycle(orbit, locs):
    """``(preperiod, period)`` of the locations ``locs`` over ``orbit``'s trajectory, from the
    union of the smallest autonomous closure holding each; None if one does not repeat.
    """
    closures = orbit.comps.closures
    held = {
        min((len(c), i) for i, c in enumerate(closures) if loc in c)[1] for loc in locs
    }
    cycs = [orbit.cycles.closures.get(i) for i in held]
    if not cycs or None in cycs:
        return None
    mu, lam = max(c[0] for c in cycs), math.lcm(*(c[1] for c in cycs))
    if mu + 2 * lam > len(orbit.rows):
        return mu, lam
    col = {c: i for i, c in enumerate(orbit.comps.persistent)}
    sub = np.ascontiguousarray(orbit.rows[:, sorted(col[c] for c in locs)])
    return projection(sub, mu, lam)


def locations(orbit, names):
    """The persistent locations named ``names``."""
    by = {C.location(loc): loc for loc in orbit.comps.persistent}
    return [by[n] for n in names if n in by]


def voice(g, nodes):
    """The SID voice (0-2) whose registers alone ``nodes`` reach in ``g`` through cells only
    (a song table read by every voice's code ties no voice), else None."""
    cells = g.subgraph(n for n, k in g.nodes(data="kind") if k != "song")
    reach = set(nodes).union(*(nx.descendants(cells, n) for n in nodes if n in cells))
    regs = {
        int(v[5:], 16) // flowsegment.VOICE
        for v in reach
        if g.nodes[v]["kind"] == "sid"
        and int(v[5:], 16) < flowsegment.VOICE * flowsegment.VOICES
    }
    return regs.pop() if len(regs) == 1 else None


def events(col):
    """Per call transition, whether the column ``col`` changes."""
    return col[1:] != col[:-1]


def deltas(col):
    """The step mod 256 of each call transition of the column ``col``."""
    return (col[1:].astype(np.int16) - col[:-1]) % 256


def motion(col):
    """Trajectory facts of one cell's values ``col``: distinct values, changes, the most
    common signed step and the count of it and of its negation, reversals of direction,
    the longest runs of one step and of no change, other changes and the values they set.
    """
    d = (deltas(col) + 128) % 256 - 128
    moved = d[d != 0]
    out = {"distinct": int(np.unique(col).size), "changes": int(moved.size)}
    out.update(calls=int(d.size), step=0, steps=0, back=0, reversals=0, run=0)
    out.update(resets=0, targets=0)
    edges = np.flatnonzero(np.diff(d) != 0) + 1
    starts, ends = np.r_[0, edges], np.r_[edges, d.size]
    vals = d[starts] if d.size else d
    lens = ends - starts
    out["held"] = int(lens[vals == 0].max(initial=0)) if d.size else 0
    if moved.size:
        steps, counts = np.unique(moved, return_counts=True)
        out["step"] = int(steps[np.argmax(counts)])
        out["steps"] = int(counts.max())
        out["back"] = int((moved == -out["step"]).sum())
        sign = np.sign(moved)
        out["reversals"] = int((sign[1:] != sign[:-1]).sum())
        out["run"] = int(lens[vals != 0].max(initial=0))
        at = np.flatnonzero(d)
        at = at[d[at] != out["step"]]
        out["resets"], out["targets"] = int(at.size), int(np.unique(col[at + 1]).size)
    return out


def span(orbit):
    """The trajectory rows of the calls observed."""
    return orbit.rows[: orbit.calls + 1]


def columns(orbit, locs):
    """The :func:`span` column of each of the persistent locations ``locs``."""
    col = {c: i for i, c in enumerate(orbit.comps.persistent)}
    rows = span(orbit)
    return {c: rows[:, col[c]] for c in locs}


def motions(orbit, locs):
    """:func:`motion` of each of the persistent locations ``locs``, by name."""
    return {C.location(c): motion(v) for c, v in columns(orbit, locs).items()}


#: The calls a latch steps by one amount in a row that make it an effect, not a jump.
RUN = 4
#: The fewest changes of a pattern row per change of its order position.
ROWS = 4
#: Trajectory shapes, by :func:`shape`.
SHAPES = ("constant", "toggle", "ramp", "oscillator", "latch")
#: The effect a modulator's shape names, per register group it feeds.
EFFECTS = {
    ("freq", "ramp"): "slide",
    ("freq", "oscillator"): "vibrato",
    ("pulse", "ramp"): "pulse sweep",
    ("pulse", "oscillator"): "pulse sweep",
    ("cutoff", "ramp"): "filter sweep",
    ("cutoff", "oscillator"): "filter sweep",
}


def shape(m):
    """The trajectory shape of a :func:`motion`: ``constant``, ``toggle`` (two values),
    ``oscillator`` (one step both ways), ``ramp`` (one step one way, resets between),
    else ``latch`` (set by jumps)."""
    if m["distinct"] < 2:
        return "constant"
    if m["distinct"] == 2:
        return "toggle"
    if 4 * m["back"] >= m["steps"] and 2 * (m["steps"] + m["back"]) >= m["changes"]:
        return "oscillator"
    if 2 * m["steps"] >= m["changes"]:
        return "ramp"
    return "latch"


def lead(motions_):
    """The :func:`motion` of the member that changes most, None for none."""
    return max(motions_.values(), key=lambda m: m["changes"], default=None)


def counter(m):
    """Whether a :func:`motion` counts: a ramp by one."""
    return shape(m) == "ramp" and abs(m["step"]) == 1


def stepped(col, step):
    """Per call transition, whether the column ``col`` moves by ``step``."""
    return deltas(col) == step % 256


def falls(col):
    """The transitions of the column ``col`` that move down (by a negative signed step)."""
    return int((deltas(col) >= 128).sum())


def positions(orbit, q, roles):
    """``{machine: {order position | pattern row}}``: a cell ``o`` of a machine with an
    address edge stepping up between resets, and a table machine cell changing :data:`ROWS`
    times as often, after every step of ``o`` at its least value (falling no more often than
    ``o`` changes) or, for a sequencer, there or just jumped off its own step."""
    of = {loc: n for n in roles for loc in locations(orbit, q.nodes[n]["members"])}
    cols = columns(orbit, of)
    ev = {c: events(v) for c, v in cols.items()}
    steps, jumps = {}, {}
    for c, n in of.items():
        m = motion(cols[c])
        jumps[c] = ev[c] & ~stepped(cols[c], m["step"])
        indexes = any(d["kind"] == "address" for _, _, d in q.out_edges(n, data=True))
        if indexes and m["step"] > 0 and shape(m) == "ramp":
            steps[c] = stepped(cols[c], m["step"])
    tables = [r for r in of if roles[of[r]][0] in ("sequencer", "program")]
    out = {}
    for o, so in steps.items():
        for r in tables:
            if r == o or ROWS * ev[o].sum() > ev[r].sum():
                continue
            least = cols[r][1:][so] == cols[r].min()
            if (
                (least | jumps[r][so]).all()
                if roles[of[r]][0] == "sequencer"
                else (least.all() and falls(cols[r]) <= ev[o].sum())
            ):
                out.setdefault(of[o], set()).add("order position")
                out.setdefault(of[r], set()).add("pattern row")
    return out


def reloads(q, n):
    """The machines indexing the song tables whose values ``n`` takes."""
    return {
        u
        for s, _, k in q.in_edges(n, data="kind")
        if k == "value" and q.nodes[s]["kind"] == "song"
        for u, _, a in q.in_edges(s, data="kind")
        if a == "address" and u != n
    }


def clocking(roles, leads, score):
    """``score`` with the timers and flags counting by one (by their ``leads`` motions)
    that gate it, to a fixpoint."""
    out, grew = set(score), True
    while grew:
        grew = False
        for n, r in roles.items():
            if n in out or r[0] not in ("timer", "flag") or not set(r[4]) & out:
                continue
            if leads[n] is not None and counter(leads[n]):
                out.add(n)
                grew = True
    return out


def timing(orbit, q, machine, score):
    """The tracker roles of a timer or flag ``machine`` (``(name, role, locations,
    lead motion)``): a ramp stepping without reset is a ``clock``; a counter gating
    registers or machines but no ``score`` machine (:func:`clocking`) a ``delay``, one
    gating the score a ``row timer`` where reloaded from the score's tables, else a
    ``tick``."""
    n, r, locs, m = machine
    held = set().union(*(orbit.comps.deps.get(loc, frozenset()) for loc in locs))
    if shape(m) == "ramp" and m["steps"] == m["changes"] and not m["reversals"]:
        return {"clock"}
    if (r[3] or r[4]) and counter(m):
        if not set(r[4]) & score:
            return {"delay"}
        return {"row timer"} if reloads(q, n) & score else {"tick"}
    if r[4] and held <= set(locs):
        return {"tick"}
    return set()


def tracker(orbit, q, roles):
    """``{machine: [tracker role]}``: ``order position`` and ``pattern row``
    (:func:`positions`); ``program`` positions by the register groups their tables drive;
    timers and flags by :func:`timing`, the score its order positions and pattern rows, else
    its sequencers, else its table machines; modulators by :func:`effects`; swings
    (:func:`swings`)."""
    out = {n: set() for n in roles}
    for n, tags in positions(orbit, q, roles).items():
        out[n] |= tags
    mots = {n: motions(orbit, locations(orbit, q.nodes[n]["members"])) for n in roles}
    leads = {n: lead(m) for n, m in mots.items()}
    score = {n for n in roles if out[n] & {"order position", "pattern row"}}
    for kinds in (("sequencer",), ("sequencer", "program")):
        score = score or {n for n, r in roles.items() if r[0] in kinds}
    score = clocking(roles, leads, score)
    for n, r in roles.items():
        m = leads[n]
        if r[0] == "program":
            out[n].add(f"program ({'/'.join(r[1])})")
        if m is None:
            continue
        if r[0] == "modulator":
            out[n] |= effects(r[1], m, max(x["run"] for x in mots[n].values()))
        if r[0] in ("timer", "flag"):
            locs = locations(orbit, q.nodes[n]["members"])
            out[n] |= timing(orbit, q, (n, r, locs, m), score)
    for n in swings(q, roles, leads, {n for n, v in out.items() if "tick" in v}):
        out[n].add("swing")
    return {n: sorted(v) for n, v in out.items() if v}


def swings(q, roles, leads, ticks):
    """The machines other than modulators and ``ticks`` whose lead motion (``leads``) is a
    toggle or oscillator setting a tick by value."""
    return {
        n
        for n, r in roles.items()
        if r[0] != "modulator"
        and n not in ticks
        and leads[n] is not None
        and shape(leads[n]) in ("toggle", "oscillator")
        and any(v in ticks for _, v, k in q.out_edges(n, data="kind") if k == "value")
    }


def effects(groups, m, run):
    """The effects of a modulator feeding register ``groups`` with lead :func:`motion`
    ``m`` (:data:`EFFECTS`): by its shape, or for a latch that runs one step for
    :data:`RUN` calls somewhere (``run``), by whether it steps both ways."""
    sh = shape(m)
    if sh == "latch" and run >= RUN:
        sh = "oscillator" if 4 * m["back"] >= m["steps"] else "ramp"
    return {EFFECTS[g, sh] for g in groups if (g, sh) in EFFECTS}


def segment(data, song=None, limit=LIMIT, scope=None):
    """``(state machine graph, orbit)`` of PSID ``data``'s play (:func:`observe`):
    tools/flowsegment.py's machines, classes and quotient over :func:`graph`, the registers
    contracted; each node's ``voice`` by its members (:func:`voice`)."""
    orbit = observe(data, song, limit, scope)
    return machine_graph(orbit), orbit


def machine_graph(orbit):
    """The state machine graph of an :class:`Orbit`, as :func:`segment` gives it."""
    g = flowsegment.contract(graph(orbit), registers(orbit))
    g = flowsegment.machines(g)
    q = flowsegment.quotient(g, flowsegment.classes(g))
    for n, members in q.nodes(data="members"):
        q.nodes[n]["voice"] = voice(g, members)
    return q


def report(q, orbit):
    """JSON summary of a state machine graph from :func:`segment`: per machine its role,
    register groups, tables, gates, cycle, feed membership, voice, tracker roles, each
    member's :func:`motion` and the lead's :func:`shape`, and the coverage."""
    roles = flowsegment.roles(q)
    track = tracker(orbit, q, roles)
    feed = set(orbit.comps.feed)
    machines = {}
    for n, r in roles.items():
        locs = locations(orbit, q.nodes[n]["members"])
        machines[n] = {
            "role": r[0],
            "groups": r[1],
            "tables": r[2],
            "gated_groups": r[3],
            "gated_machines": r[4],
            "members": q.nodes[n]["members"],
            "cycle": cycle(orbit, locs),
            "feed": bool(feed & set(locs)),
            "voice": q.nodes[n]["voice"],
            "tracker": track.get(n, []),
            "motion": motions(orbit, locs),
        }
        lead_ = lead(machines[n]["motion"])
        machines[n]["shape"] = None if lead_ is None else shape(lead_)
    return {
        **flowsegment.summary(q),
        "roles": dict(Counter(m["role"] for m in machines.values())),
        "machines": machines,
        "coverage": {
            "calls": orbit.calls,
            "scope": orbit.scope,
            "repeated": orbit.repeated,
            "feed_cycle": orbit.cycles.feed,
            "persistent": len(orbit.comps.persistent),
            "feed": len(feed),
            "closures": len(orbit.comps.closures),
        },
    }


COLOUR = {
    "sequencer": "#f4a582",
    "program": "#fddbc7",
    "modulator": "#d1e5f0",
    "timer": "#b8e186",
    "flag": "#e0e0e0",
}
LINE = {"address": "dashed", "control": "dotted", "value": "solid"}


def dot(q, rep):
    """Graphviz DOT text of a state machine graph with :func:`report`'s ``rep``: machines
    coloured by role, labelled with their cycle, table count and tracker roles, clustered per
    voice; song tables contracted into the paths through them; control edges grey."""
    machines = rep["machines"]
    shown = flowsegment.contract(q, [n for n, k in q.nodes(data="kind") if k == "song"])

    def line(n):
        m = machines.get(n)
        if m is None:
            return f'"{n}" [shape=box, style=filled, fillcolor="lightblue"];'
        label = [n, m["role"] + ("" if m["feed"] else ", arithmetic")]
        if m["shape"]:
            label.append(m["shape"])
        if m["cycle"]:
            mu, lam = m["cycle"]
            label.append(f"period {lam}, preperiod {mu}")
        if m["tables"]:
            label.append(f"{len(m['tables'])} tables")
        text = "\\n".join(label + m["tracker"])
        style = "filled" if m["feed"] else "filled,dashed"
        return (
            f'"{n}" [label="{text}", style="{style}", fillcolor="{COLOUR[m["role"]]}"];'
        )

    by = {}
    for n in shown:
        by.setdefault(q.nodes[n]["voice"], []).append(n)
    out = ["digraph machines {", "rankdir=LR;", "node [fontsize=10];"]
    for v, ns in sorted(by.items(), key=lambda kv: (kv[0] is None, kv[0] or 0)):
        if v is not None:
            out.append(
                f'subgraph cluster_voice{v} {{ label="voice {v + 1}"; color=grey;'
            )
        out += [line(n) for n in ns]
        if v is not None:
            out.append("}")
    out.append('subgraph cluster_legend { label="legend"; fontsize=10;')
    for r, fill in COLOUR.items():
        out.append(f'"legend {r}" [label="{r}", style=filled, fillcolor="{fill}"];')
    out.append(
        '"legend arithmetic" [label="outside the feed set", style="filled,dashed"];'
    )
    out.append("}")
    for u, v, d in shown.edges(data=True):
        width = min(1 + d["weight"] / 4, 4)
        extra = ', color="grey60", constraint=false' if d["kind"] == "control" else ""
        out.append(
            f'"{u}" -> "{v}" [style={LINE[d["kind"]]}, penwidth={width:.1f}{extra}];'
        )
    return "\n".join(out + ["}"]) + "\n"


def main(argv=None):
    """CLI: write OUT.dot, OUT.png, OUT.svg and OUT.json of a PSID's play state machines."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psid")
    ap.add_argument("out", help="output path stem")
    ap.add_argument("--song", type=int, help="1-based subtune (default: start song)")
    ap.add_argument("--limit", type=int, default=LIMIT, help="the most calls run")
    runscope.arguments(ap)
    args = ap.parse_args(argv)
    song = None if args.song is None else args.song - 1
    psid = pathlib.Path(args.psid).read_bytes()
    q, orbit = segment(psid, song, args.limit, runscope.asked(args))
    rep = report(q, orbit)
    stem = args.out
    flowgraph.render(f"{stem}.dot", dot(q, rep), "png", "svg")
    pathlib.Path(f"{stem}.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(json.dumps({k: rep[k] for k in ("nodes", "roles", "coverage")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
