"""Entry points of a player beyond init and play, found beside them and called as a host would.

A table of ``JMP abs`` slots at the image's load address or beside init and play names the
player's other entries (stop, sound effect, volume, tempo); each is called from each song
state with host-API register values and play run on after it (docs/forced.md#entries).
"""

import itertools
from dataclasses import dataclass, field

import numpy as np
from jennings.coverage import components as C
from jennings.coverage.cfg import JMP, LEN, STOPS
from jennings.opcodes import ILLEGAL_OPCODES
from tqdm import tqdm

import forced
import sidtrace
import walkback

#: The values A, X and Y each take in an entry call.
VALUES = (0, 1, 0x7F, 0x80, 0xFF)
#: The calls of play before an entry's second calling point.
AFTER = 50
#: The calls of play run on after an entry call.
FOLLOW = walkback.WINDOW
#: The bytes of one table slot: a ``JMP abs``.
STRIDE = 3
#: Opcodes a decode of unrun code stops at as implausible: BRK and the illegal opcodes.
IMPLAUSIBLE = np.isin(np.arange(256), [0x00, *ILLEGAL_OPCODES])
#: The ends of a :func:`decode` that make a plausible run of code.
PLAUSIBLE = ("stop", "joins")


def decode(mem, at, left, starts):
    """(instructions, end, last byte) of a linear decode of `mem` from `at` over `left`: `end`
    ``stop`` at an exit or ``JMP``, ``joins`` where it reaches an instruction start of
    `starts`, else where it stops being plausible (``opcode``, ``data``)."""
    n = 0
    while left[at]:
        if IMPLAUSIBLE[mem[at]]:
            return n, "opcode", at - 1
        n, step = n + 1, int(LEN[mem[at]])
        if int(mem[at]) in STOPS:
            return n, "stop", at + step - 1
        at = (at + step) & 0xFFFF
    return n, "joins" if starts[at] else "data", at - 1


def _target(mem, at):
    """The operand word of the instruction at `at`."""
    return int(mem[at + 1]) | int(mem[at + 2]) << 8


def vectors(mem, span, starts):
    """The ``JMP abs`` slots, :data:`STRIDE` bytes apart, running on from and back from each
    of `starts`, every byte and target inside `span` (bool [65536]), ascending."""
    out = set()
    for a in starts:
        for at, step in ((a, STRIDE), (a - STRIDE, -STRIDE)):
            while 0 <= at <= 0xFFFD and span[at : at + STRIDE].all():
                if mem[at] != JMP or not span[_target(mem, at)]:
                    break
                out.add(at)
                at += step
    return sorted(out)


def anchors(mem, span, entries, untouched):
    """Where entry tables may run from: the image's load address, the `entries` ``(init,
    play)``, and each untouched ``JMP`` to one of them."""
    pcs = np.flatnonzero(span[:0xFFFE] & untouched[:0xFFFE] & (mem[:0xFFFE] == JMP))
    words = mem[pcs + 1].astype(np.int64) | mem[pcs + 2].astype(np.int64) << 8
    return sorted(
        {int(span.argmax()), *entries, *pcs[np.isin(words, entries)].tolist()}
    )


def kind(mem, target, entries, untouched, starts):
    """What a slot's `target` is: ``init`` or ``play`` (`entries`), ``code`` (a start of
    `starts`), ``decodes`` (`untouched` bytes decoding to an exit or run code), ``inside``
    (another instruction's byte) or ``data``."""
    if target in entries:
        return ("init", "play")[entries.index(target)]
    if starts[target]:
        return "code"
    if untouched[target] and decode(mem, target, untouched, starts)[1] in PLAUSIBLE:
        return "decodes"
    return "inside" if forced.inside(mem, starts)[target] else "data"


def found(mem, span, entries, untouched, starts):
    """``[{slot, target, kind}]`` of the :func:`vectors` slots from the :func:`anchors` that
    no run touches, each target's :func:`kind`; `entries` ``(init, play)``."""
    out = []
    for slot in vectors(mem, span, anchors(mem, span, entries, untouched)):
        if untouched[slot : slot + STRIDE].all():
            t = _target(mem, slot)
            k = kind(mem, t, list(entries), untouched, starts)
            out.append({"slot": slot, "target": t, "kind": k})
    return out


@dataclass
class Runs:
    """The entry runs of a tune: per song state the edge keys they and play after them add
    (`edges`), per slot its kept calls, rejections and new instruction counts (`slots`).
    """

    edges: list
    slots: list = field(default_factory=list)


def _points(image, play):
    """The machines an entry is called from: the post-init `image`, and after :data:`AFTER`
    calls of play where they return."""
    out = [C.machine(image)]
    ran = C.Calls(image, play, max_cycles=sidtrace.MAX_CYCLES)
    forced.Inputs().attach(ran.machine)
    try:
        ran.run(AFTER)
        out.append(C.machine(ran.machine))
    except RuntimeError:
        pass
    return out


def call(point, slot, regs, rule):
    """(edge keys, RAM after) of one call of `slot` from machine `point` with ``(A, X, Y)``
    `regs`, or the rule it breaks (as :func:`walkback.observe` gives it)."""
    m = C.machine(point)
    m.x, m.y = regs[1], regs[2]
    ran = C.Calls(m, slot, acc=regs[0], max_cycles=sidtrace.MAX_CYCLES)
    forced.Inputs().attach(ran.machine)
    got = walkback.checked(ran, bytes(point.memory), 1, rule)
    return got if isinstance(got, str) else (got[0], bytes(ran.machine.memory))


class _Caller:
    """The calls of one tune's entries: the edge keys `known` so far, the run rule's bytes."""

    def __init__(self, w, runs, progress):
        self.w, self.runs, self.progress = w, runs, progress
        self.known = np.unique(np.concatenate([w.search.edges, w.extra]))
        self.before = forced.instructions(self.known)
        self.allowed = w.span & ~w.search.song

    def rule(self):
        """The :class:`forced.Code` the next call keeps to."""
        return forced.Code(
            self.allowed, forced.starts(self.known), self.w.search.stored
        )

    def slot(self, slot):
        """The stats of calling `slot` from every state's :func:`_points` with every
        register triple and running play on after each distinct RAM it leaves."""
        stats, mine = {"slot": slot, "calls": 0, "rejected": {}}, [[], []]

        def keep(k, got, which):
            self.known = np.union1d(self.known, got)
            mine[which].append(got)
            self.runs.edges[k] = np.union1d(self.runs.edges[k], got)

        def reject(why):
            stats["rejected"][why] = stats["rejected"].get(why, 0) + 1

        for k, image in enumerate(self.w.states):
            after = set()
            for point in _points(image, self.w.play):
                for regs in itertools.product(VALUES, repeat=3):
                    self.progress.update()
                    got = call(point, slot, regs, self.rule())
                    if isinstance(got, str):
                        reject(got)
                        continue
                    stats["calls"] += 1
                    keep(k, got[0], 0)
                    after.add(got[1])
            for ram in after:
                got = walkback.observe(ram, self.w.play, FOLLOW, self.rule())
                if isinstance(got, str):
                    reject(f"play after it: {got}")
                    continue
                keep(k, got[0], 1)
        stats["ran"], stats["after"] = (
            np.setdiff1d(
                forced.instructions(np.concatenate([np.zeros(0, np.int64), *e])),
                self.before,
            ).tolist()
            for e in mine
        )
        return stats


def run(w, slots):
    """The :class:`Runs` of the `slots` (:func:`found`) of :class:`walkback.Walked` `w`: a
    slot to init or play an edge to itself in every state, any other called with every
    ``(A, X, Y)`` of :data:`VALUES` from each :func:`_points` and play run on after it.
    """
    vec = [s["slot"] * 0x10001 for s in slots if s["kind"] in ("init", "play")]
    out = Runs([np.asarray(vec, np.int64) for _ in w.states])
    todo = [s["slot"] for s in slots if s["kind"] not in ("init", "play")]
    total = len(todo) * len(w.states) * 2 * len(VALUES) ** 3
    with tqdm(total=total, desc="entries", unit="call", mininterval=1) as progress:
        caller = _Caller(w, out, progress)
        out.slots = [caller.slot(slot) for slot in todo]
    return out
