"""RAM below the C64's devices, moved to addresses of its own (docs/scope.md).

A flat lift tells a device from RAM by the address alone. `below` finds the instructions that
use a device's address while the 6510 port maps RAM there, and `Underlay` gives that RAM free
pages, so that a program holding both becomes a flat one that does the same.
"""

import functools
from dataclasses import dataclass, replace

from awhbitahl import banked, runfacts
from cloudchaymber import isa, masks
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from vagrant_moses.memmap import VOLATILE

from answers import io_mapped

#: The devices' addresses.
DEVICE = masks.mask(VOLATILE)
#: The opcodes `runs` sets the port with.
PHP, PLP, LDA, STA, JMP = 0x08, 0x28, 0xA9, 0x85, 0x4C
#: What the read-modify-writes add to the port.
STEP = {"INC": 1, "DEC": -1}
#: The modes whose operand is the address, or the address an index is added to.
ABSOLUTE = ("abs", "absx", "absy")
#: The stores whose value depends on the high byte of their address.
HIGH_BYTE = ("SHA", "SHX", "SHY", "TAS")


@functools.lru_cache(maxsize=16)
def runs(images, play, calls):
    """The mapped facts of `play` from each of `images` over `calls` (one count each, None:
    every call), by awhbitahl's banked orbit: ``bank_accesses`` by the port's bits. Each call
    is entered with the port of the image."""
    counts = calls or (None,) * len(images)
    return tuple(_run(image, play, n) for image, n in zip(images, counts))


def _run(image, play, calls):
    """One of `runs`. The orbit carries the port from call to call, so a play that stores to
    it is run again through code setting it, in bytes the first run leaves alone: memory is
    flat there, and what the port maps changes nothing else."""

    def orbit(memory, pc):
        ram = banked.Map()
        return banked.certify([memory], pc, (), ram, runfacts.LIMIT, calls)

    facts = orbit(image, play)
    if not any(w and at & {0, 1} for (_, w), at in facts.accesses.items()):
        return facts
    ddr, port = image[:2]
    enter = [PHP, LDA, ddr, STA, 0, LDA, port, STA, 1, LDA, 0, PLP]
    enter = bytes([*enter, JMP, *play.to_bytes(2, "little")])
    used = DEVICE | masks.mask(at=sorted(set().union(*facts.accesses.values())))
    used[:0x200] = True
    used[list(code([image], [facts]))] = True
    free = np.flatnonzero(
        ~sliding_window_view(used, len(enter)).any(axis=1),
    )
    if not free.size:
        raise runfacts.Unproven("no memory is free to set the port from")
    at = int(free[0])
    own = range(at, at + len(enter))
    facts = orbit(image[:at] + enter + image[own.stop :], at)
    return replace(facts, executed=facts.executed.difference(own))


def code(images, ran):
    """The bytes of the instructions the runs `ran` from `images` execute."""
    return {
        pc + k & 0xFFFF
        for image, facts in zip(images, ran)
        for pc in facts.executed
        for k in range(isa.length(image[pc]))
    }


def sites(ran):
    """``(ram, io)`` of `ran` (`runs`): the addresses each instruction reaches as memory, and
    those it reaches as a device's, ``{pc: set}`` each."""
    ram, io = {}, {}
    for facts in ran:
        for (pc, _, bank), at in facts.bank_accesses.items():
            seen = {a for a in at if io_mapped(7, bank) and DEVICE[a]}
            io.setdefault(pc, set()).update(seen)
            ram.setdefault(pc, set()).update(at - seen)
    return ram, io


def reached(got):
    """bool [65536]: the addresses `got` (one of `sites`) holds."""
    return masks.mask(at=sorted(set().union(*got.values())))


def below(ran, device):
    """``{pc: addresses}`` of the instructions of `ran` (`runs`) that reach as memory an address
    the lift takes for a `device` (bool [65536]), and of those sharing memory with them.
    """
    ram, _ = sites(ran)
    held = set(np.flatnonzero(reached(ram) & device).tolist())
    found = {}
    while True:
        more = {pc: at for pc, at in ram.items() if pc not in found and at & held}
        if not more:
            return found
        found |= more
        held.update(*more.values())


def _refuse(pc, why):
    raise runfacts.Unproven(f"${pc:04X} uses the RAM below a device, but {why}")


def separable(images, ran, found):
    """``{pc: {(opcode, operand's high byte)}}`` of the instructions `found` (`below`), as the
    runs `ran` from `images` hold them; :class:`awhbitahl.runfacts.Unproven` where another
    operand does not move the addresses of one and nothing else."""
    _, io = sites(ran)
    executed = frozenset().union(*(facts.executed for facts in ran))
    loaded, stored = (
        set().union(*(at for f in ran for (_, w), at in f.accesses.items() if w is s))
        for s in (False, True)
    )
    moved = set().union(*found.values())
    out = {}
    for pc in sorted(found):
        if any(DEVICE[a] for a in io[pc]):
            _refuse(pc, "the device too, by the port")
        out[pc] = {
            (image[pc], image[pc + 2])
            for image, facts in zip(images, ran)
            if pc in facts.executed
        }
        for op, _ in out[pc]:
            name, mode = isa.OPCODES[op]
            if mode not in ABSOLUTE or name in HIGH_BYTE:
                _refuse(pc, f"its address is no operand ({name} {mode})")
        if stored & {pc, pc + 2} or pc + 2 in loaded or {pc + 1, pc + 2} & executed:
            _refuse(pc, "its operand is data or code too")
    if run := moved & code(images, ran):
        _refuse(min(run), "it is code")
    return out


@dataclass(frozen=True)
class Underlay:
    """The memory at `moved` (ascending addresses) placed `pages` pages up, the operands of
    `insns` (`separable`'s) with it."""

    insns: dict
    moved: tuple
    pages: int

    def json(self):
        """The JSON-ready record: the instructions, the addresses' hull and where it is."""
        lo, hi = self.moved[0], self.moved[-1]
        to = lo + (self.pages << 8) & 0xFFFF
        return {"pcs": sorted(self.insns), "from": [lo, hi], "to": [to, to + hi - lo]}

    def to(self):
        """The addresses the memory is moved to, in the order of `moved`."""
        return (np.array(self.moved) + (self.pages << 8)) & 0xFFFF

    def image(self, memory):
        """`memory` with the bytes and the operands moved."""
        out = np.frombuffer(memory, np.uint8).copy()
        out[self.to()] = out[list(self.moved)]
        for pc, held in self.insns.items():
            if (memory[pc], memory[pc + 2]) in held:
                out[pc + 2] = (memory[pc + 2] + self.pages) & 0xFF
        return out.tobytes()


def place(insns, found, ran, used, end):
    """The :class:`Underlay` of the instructions `found` (`below`, `insns` their
    `separable`) in memory not `used` (bool [65536]) that no index of theirs leaves: the first
    at or after `end`, else the last before it."""
    moved = tuple(sorted(set().union(*found.values())))
    bases = {
        base
        for facts in ran
        for (pc, *_), pairs in facts.bank_bases.items()
        if pc in found
        for base, _ in pairs
    }
    room = np.add.outer(sorted(bases), np.arange(0x100)).astype(int).ravel()
    room = np.union1d(room, moved)
    at = np.add.outer(np.arange(0x100) << 8, room) & 0xFFFF
    free = np.flatnonzero(~used[at].any(axis=1))
    if not free.size:
        raise runfacts.Unproven("no memory is free for the RAM below the devices")
    to = (moved[0] + (free << 8)) & 0xFFFF
    after = to >= end
    best = np.argmin(np.where(after, to, 0x20000 - to))
    return Underlay(insns, moved, int(free[best]))


def _stored(images, facts, pc, stores):
    """The function from the port's bits before the store at `pc` to it to the set of those
    after: of ``INC``, ``DEC`` and a store of the constant each instruction before it loads,
    else any the certified values of the port allow (`stores`: the bytes play stores to).
    """
    any_of = {v & 7 for v in (facts.cells or {}).get(1, range(8))}
    before = [a for a, b in facts.edges if b == pc]
    fixed = stores.isdisjoint({pc, *before, *(a + 1 for a in before)})
    names = {isa.OPCODES[image[pc]][0] for image in images}
    name = names.pop() if len(names) == 1 and fixed else None
    if name in STEP:
        return lambda v: {v + STEP[name] & 7}
    load = ("LD" + name[2:], "imm") if name in ("STA", "STX", "STY") else None
    loads = {(isa.OPCODES[m[a]], m[a + 1] & 7) for m in images for a in before}
    if loads and all(op == load for op, _ in loads):
        any_of = {v for _, v in loads}
    return lambda _: any_of


def ports(images, facts, known):
    """``{pc: port bits}`` at each instruction the transfers of `facts` reach from those of
    `known` (the same, left as given), through what each store to the port may leave."""
    writes = [(pc, at) for (pc, w), at in facts.accesses.items() if w]
    stores = set().union(*(at for _, at in writes))
    out = {}
    for pc, at in writes:
        if 0 in at:
            out[pc] = lambda _: set(range(8))
        elif 1 in at:
            out[pc] = _stored(images, facts, pc, stores)
    after = {}
    for a, b in facts.edges:
        after.setdefault(a, []).append(b)
    held = {pc: set(bits) for pc, bits in known.items()}
    todo = list(held)
    while todo:
        pc = todo.pop()
        left = set().union(*map(out[pc], held[pc])) if pc in out else held[pc]
        for q in after.get(pc, ()):
            if q not in known and not left <= held.setdefault(q, set()):
                held[q] |= left
                todo.append(q)
    return held


def _unmapped(facts, held):
    """The instructions of `facts` that use a device's address where the port, `held`
    (`ports`), is not shown to map the devices in."""
    return {
        pc
        for (pc, _), at in facts.accesses.items()
        if DEVICE[list(at)].any()
        and not (held.get(pc) and all(io_mapped(7, v) for v in held[pc]))
    }


def keeps_io(images, facts, play):
    """Whether the certified `facts` of `play` from `images` show the devices mapped in at
    every use of their addresses, each call entered with the port of its image."""
    if any(image[0] & 7 != 7 for image in images):
        return False
    held = ports(images, facts, {play: {image[1] & 7 for image in images}})
    return not _unmapped(facts, held)


def unplaced(images, ran, facts):
    """The instructions `facts` add to those of `ran` (`runs` from `images`) that use a
    device's address where the port, from what it is in `ran`, may map RAM."""
    known = {}
    for held in ran:
        for pc, bits in held.banks.items():
            known.setdefault(pc, set()).update(bits)
    return _unmapped(facts, ports(images, facts, known)) - known.keys()


def without(facts, pcs):
    """`facts` with the instructions `pcs` not run: a path to one stops there."""

    def kept(held):
        return held and {k: at for k, at in held.items() if k[0] not in pcs}

    return replace(
        facts,
        executed=facts.executed - pcs,
        edges=frozenset(e for e in facts.edges if e[0] not in pcs),
        accesses=kept(facts.accesses),
        slots=kept(facts.slots),
        bases=kept(facts.bases),
    )
