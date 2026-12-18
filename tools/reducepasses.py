"""The reduction passes of tools/reduce.py, each from what play's bounded run shows.

A pass is a generator over a :class:`reduce.Reducer`: it reads the reducer's current tune
and run each time it resumes and yields a :class:`Proposal` for the driver to search
(docs/reduce.md).
"""

from dataclasses import dataclass, replace

import numpy as np
from awhbitahl import components
from cloudchaymber.isa import OPCODES
from pysidtracker.detect import JMP_ABS

#: Proposal modes: atoms halved as a set, tried in order, or bisected from the largest cut.
SUBSET, FIRST, BISECT = "subset", "first", "bisect"
#: The byte an inert byte becomes, and the opcode a sliced instruction's bytes become.
FILL, NOP = 0x00, 0xEA
#: The chunks a pass's many atoms are halved down to where they cannot all be taken.
CHUNKS = 32
#: The most songs left for which each is tried alone.
SINGLES = 8
#: The lengths of the end marker a sequence may carry: the marker, or it and an argument.
TAILS = (1, 2)
#: The calls of play the counter pass traces from each start state.
TRACED = 2048
#: The key bits of the native core's access log: ``pc << 17 | store << 16 | addr``.
STORE, ADDR = 1 << 16, 0xFFFF
#: The opcodes that load an immediate, and those that count a memory cell down.
IMMEDIATE = frozenset(
    op
    for op, (name, mode) in OPCODES.items()
    if name in ("LDA", "LDX", "LDY") and mode == "imm"
)
DECREMENT = frozenset(op for op, (name, _) in OPCODES.items() if name == "DEC")
#: The opcode of ``LDA #``, which with ``JMP abs`` makes the stub that selects a song.
LDA_IMM = 0xA9
#: Instruction lengths by addressing mode, 2 for the modes not named.
LENGTHS = {"impl": 1, "acc": 1, "abs": 3, "abx": 3, "aby": 3, "ind": 3}


@dataclass(frozen=True)
class Proposal:
    """Candidates for the driver: `atoms`, each a tune or ``(address, value)`` edits of the
    current one, searched as `mode` says; a set search stops halving at `grain` atoms.
    """

    mode: str
    atoms: tuple
    grain: int = 1


def editable(r):
    """bool [65536]: the image bytes whose value play starts from, those init leaves."""
    return r.current.span() & ~r.run.init_stores


def song_data(r):
    """bool [65536]: the editable bytes play loads and neither stores nor executes."""
    return editable(r) & r.run.loads & ~r.run.stores & ~r.run.code


def tables(r):
    """{pc: ascending addresses} of the song data each load site of play reads, the sites
    that read any other byte left out, smallest table first."""
    data = song_data(r)
    got = {pc: at for pc, at in r.run.site_loads().items() if data[at].all()}
    return dict(sorted(got.items(), key=lambda kv: (len(kv[1]), kv[0])))


def one_song(r):
    """Keep fewer songs: the header's count bisected down, then where at most
    :data:`SINGLES` are left one song alone, reached through a stub appended to the image
    that loads its number and jumps to init; the start song first."""
    head, tune = r.current.head, r.current
    counts = [
        replace(tune, head=head.replace(songs=k, start_song=min(head.start_song, k)))
        for k in range(1, head.songs)
    ]
    yield Proposal(BISECT, tuple(counts))
    head, tune = r.current.head, r.current
    if not 1 < head.songs <= SINGLES:
        return
    end = tune.load + len(tune.image)
    init = head.init_address or tune.load
    atoms = []
    for song in sorted(range(1, head.songs), key=lambda s: s != head.start_song - 1):
        stub = bytes([LDA_IMM, song, JMP_ABS, init & 0xFF, init >> 8])
        fields = {"songs": 1, "start_song": 1, "init_address": end}
        if end + len(stub) <= 0x10000:
            atoms.append(
                replace(tune, head=head.replace(**fields), image=tune.image + stub)
            )
    yield Proposal(FIRST, tuple(atoms))


def inert(r):
    """Fill the image bytes neither play nor init touches, in chunks where not all can be."""
    mem = np.frombuffer(r.current.image, np.uint8)
    full = np.zeros(0x10000, np.uint8)
    full[r.current.load : r.current.load + len(mem)] = mem
    idle = r.current.span() & ~r.run.touched & ~r.run.init & (full != FILL)
    atoms = tuple(((a, FILL),) for a in np.flatnonzero(idle).tolist())
    yield Proposal(SUBSET, atoms, max(1, len(atoms) // CHUNKS))


def trim(r):
    """Drop the image's trailing fill bytes neither play nor init touches."""
    tune = r.current
    idle = (~r.run.touched & ~r.run.init)[tune.load : tune.load + len(tune.image)]
    keep = np.frombuffer(tune.image, np.uint8) != FILL
    last = np.flatnonzero(keep | ~idle)
    n = int(last[-1]) + 1 if last.size else 0
    if 0 < n < len(tune.image):
        yield Proposal(FIRST, (replace(tune, image=tune.image[:n]),))


def voice_tables(r):
    """Ascending address tuples of the song data tables one load site reads once per voice:
    as many bytes as voices, evenly spaced."""
    out = set()
    for at in tables(r).values():
        if len(at) == r.voices > 1 and np.unique(np.diff(at)).size == 1:
            out.add(tuple(at.tolist()))
    return sorted(out)


def voices(r):
    """Give one voice another's entries of every per-voice song data table, so that it
    plays the other's data; each ordered pair of voices in turn."""
    for dst in range(r.voices):
        for src in range(r.voices):
            mem = r.run.mem
            edits = tuple(
                (t[dst], int(mem[t[src]]))
                for t in voice_tables(r)
                if mem[t[dst]] != mem[t[src]]
            )
            if src != dst and edits:
                yield Proposal(FIRST, (edits,))


def segments(r, pc, tail):
    """``(start, end, marker)`` of each sequence load site `pc` reads: a contiguous run of
    its table ends with its `tail` marker bytes, and each occurrence of them ends a
    sequence; `end` the marker's address, sequences that are only a marker left out."""
    at = tables(r).get(pc)
    if at is None:
        return []
    mem, out = r.run.mem, []
    for run in np.split(at, np.flatnonzero(np.diff(at) != 1) + 1):
        if len(run) <= tail:
            continue
        lo, hi = int(run[0]), int(run[-1]) + 1
        body = mem[lo:hi]
        marker = tuple(body[-tail:].tolist())
        hit = np.ones(len(body) - tail + 1, bool)
        for k, v in enumerate(marker):
            hit &= body[k : len(body) - tail + 1 + k] == v
        start = lo
        for end in (np.flatnonzero(hit) + lo).tolist():
            if end > start:
                out.append((start, end, marker))
            start = max(start, end + tail)
    return out


def _mark(at, marker):
    """The edits that write `marker` at address `at`."""
    return tuple((at + k, v) for k, v in enumerate(marker))


def sequences(r):
    """Shorten the sequences of song data: each table's end marker, a value the table
    already holds, moved earlier; every sequence emptied at once, then each bisected."""
    for tail in TAILS:
        for pc in list(tables(r)):
            found = segments(r, pc, tail)
            yield Proposal(SUBSET, tuple(_mark(s, m) for s, _, m in found))
            done = set()
            while True:
                left = [
                    g
                    for g in segments(r, pc, tail)
                    if g[1] not in done and g[1] - g[0] > 1
                ]
                if not left:
                    break
                start, end, marker = left[0]
                done.add(end)
                yield Proposal(
                    BISECT, tuple(_mark(p, marker) for p in range(start + 1, end))
                )


def traced(r):
    """int64 ``(keys, call)``: play's data accesses in order over the first :data:`TRACED`
    calls from each start state, and the call each belongs to."""
    keys, call, n = [np.zeros(0, np.int64)], [np.zeros(0, np.int64)], 0
    for state in r.run.states:
        mpu = components.machine(state)
        for _ in range(min(TRACED, r.run.calls)):
            _, log = mpu.run_to_rts_accesses(r.run.play, 0, r.caps.max_cycles)
            log = np.asarray(log, np.uint64).astype(np.int64)
            keys.append(log)
            call.append(np.full(len(log), n, np.int64))
            n += 1
    return np.concatenate(keys), np.concatenate(call)


def reloads(r):
    """{store pc: ascending addresses} of the bytes counters are reloaded from: for each
    store to a cell play decrements by another instruction, the operand of the immediate
    load just before it, else the song data byte loaded last before it in the call."""
    mem, starts = r.run.mem, set(r.run.starts.tolist())
    keys, call = traced(r)
    store, pcs, addrs = keys & STORE != 0, keys >> 17, keys & ADDR
    counting = np.isin(mem[pcs], list(DECREMENT))
    cells = np.unique(addrs[store & counting])
    at = np.flatnonzero(store & ~counting & np.isin(addrs, cells))
    prev = np.maximum.accumulate(np.where(~store, np.arange(len(keys)), -1))[at]
    same = (call[prev] == call[at]) & (prev >= 0)
    ok, data, out = editable(r) & ~r.run.stores, song_data(r), {}
    for pc, source, held in zip(pcs[at].tolist(), addrs[prev].tolist(), same.tolist()):
        if pc - 2 in starts and int(mem[pc - 2]) in IMMEDIATE:
            found = pc - 1 if ok[pc - 1] else None
        else:
            found = source if held and data[source] else None
        if found is not None:
            out.setdefault(pc, set()).add(found)
    return {pc: sorted(v) for pc, v in sorted(out.items())}


def counters(r):
    """Shrink what counters are reloaded with: every source of one reload site to the
    smallest value among them, then a site's single source bisected down from 1."""
    for pc in list(reloads(r)):
        sources = reloads(r).get(pc, [])
        mem = r.run.mem
        low = min((int(mem[a]) for a in sources), default=0)
        yield Proposal(SUBSET, tuple(((a, low),) for a in sources if mem[a] > low))
        sources = reloads(r).get(pc, [])
        if len(sources) == 1 and r.run.mem[sources[0]] > 1:
            value = int(r.run.mem[sources[0]])
            yield Proposal(BISECT, tuple(((sources[0], v),) for v in range(1, value)))


def instructions(r):
    """``(pc, length)`` ascending of the executed instructions a slice may replace: every
    byte editable, never stored, and not already all :data:`NOP`."""
    mem, ok = r.run.mem, editable(r) & ~r.run.stores
    out = []
    for pc in r.run.starts.tolist():
        n = LENGTHS.get(OPCODES.get(int(mem[pc]), ("", "impl"))[1], 2)
        if (
            pc + n <= 0x10000
            and ok[pc : pc + n].all()
            and (mem[pc : pc + n] != NOP).any()
        ):
            out.append((pc, n))
    return out


def slice_code(r):
    """Experimental: replace executed instructions by NOPs, each call, then the others in
    chunks, with no dependence information; the caps and the test alone decide."""
    for calls in (True, False):
        mem = r.run.mem
        atoms = [
            tuple((pc + k, NOP) for k in range(n))
            for pc, n in instructions(r)
            if (OPCODES.get(int(mem[pc]), ("",))[0] == "JSR") == calls
        ]
        yield Proposal(
            SUBSET, tuple(atoms), 1 if calls else max(1, len(atoms) // CHUNKS)
        )


#: Every pass by name; a new pass is an entry here.
PASSES = {
    "one_song": one_song,
    "inert": inert,
    "voices": voices,
    "sequences": sequences,
    "counters": counters,
    "trim": trim,
    "slice": slice_code,
}
#: The passes run unless ``--passes`` names others, in order: cheapest and safest first.
DEFAULT = ("one_song", "inert", "voices", "sequences", "counters", "trim")
