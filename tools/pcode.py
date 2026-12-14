"""Per-instruction data flow and P-Code evaluation of the trace records tools/walkback.py
walks: what each record sets from which inputs, and its value over many values of one.
"""

from functools import lru_cache

import numpy as np
from awhbitahl.coverage.cfg import JSR
from awhbitahl.dataflow import REGISTERS, flow
from deity_informant import lift
from deity_informant.lifter import bus_only

#: The bits of P each flag is.
FLAGS = {"C": 0, "Z": 1, "I": 2, "D": 3, "B": 4, "V": 6, "N": 7}
#: The register varnode offsets by name.
OFFSET = {name: off for off, name in REGISTERS.items()}


def stack(sp, k):
    """The stack byte `k` above `sp`."""
    return 0x100 | ((sp + k) & 0xFF)


def _at(pc, code):
    """A blank address space holding instruction bytes `code` at `pc`."""
    mem = bytearray(0x10000)
    for i, b in enumerate(code):
        mem[(pc + i) & 0xFFFF] = b
    return mem


@lru_cache(maxsize=None)
def _shape(pc, code, nloads, nstores, addressed):
    """`flow` of instruction bytes `code` at `pc` with placeholder accesses and operands."""
    return flow(
        _at(pc, code),
        pc,
        [("L", i) for i in range(nloads)],
        [("S", i) for i in range(nstores)],
        {1: ("O", 1), 2: ("O", 2)},
        addressed=addressed,
    )


def outputs(rec):
    """{location: (value inputs, address inputs)} the trace record `rec` sets: the bytes and
    registers its value is computed from, and those only its loads' addresses are; a JSR's
    pushed return address constant."""
    return _outputs(rec[:3] + rec[4:])


@lru_cache(maxsize=1 << 16)
def _outputs(rec):
    """:func:`outputs` of a record without its loaded values."""
    pc, code, loads, stores, sp, smc = rec
    names = {("L", i): a for i, a in enumerate(loads)}
    names.update((("S", i), a) for i, a in enumerate(stores))
    names.update((("O", k), (pc + k) & 0xFFFF) for k in smc)

    def named(deps):
        return frozenset(
            names.get(d, d) for d in deps if isinstance(d, str) or d in names
        )

    full, value = (_shape(pc, code, len(loads), len(stores), a) for a in (True, False))
    out = {
        names.get(k, k): (named(value.get(k, ())), named(v) - named(value.get(k, ())))
        for k, v in full.items()
    }
    if code[0] == JSR:
        out.update(
            {stack(sp, 0): (frozenset(),) * 2, stack(sp, -1): (frozenset(),) * 2}
        )
    return out


@lru_cache(maxsize=None)
def lifted(pc, code):
    """deity-informant's lift of instruction bytes `code` at `pc`, its bus-only op indices."""
    rec = lift(_at(pc, code), pc)
    return rec, frozenset(bus_only(rec["ops"]))


class Unsupported(Exception):
    """An instruction's P-Code the evaluator does not take."""


_BINARY = {
    "INT_ADD": np.add,
    "INT_SUB": np.subtract,
    "INT_AND": np.bitwise_and,
    "INT_OR": np.bitwise_or,
    "INT_XOR": np.bitwise_xor,
    "INT_LEFT": np.left_shift,
    "INT_RIGHT": np.right_shift,
    "INT_EQUAL": np.equal,
    "INT_NOTEQUAL": np.not_equal,
    "INT_LESS": np.less,
    "INT_LESSEQUAL": np.less_equal,
}


def extent(mask, at):
    """``[lo, hi)``: the run of set bytes of `mask` (bool [65536]) holding `at`, empty where
    `at` is not set."""
    if not mask[at]:
        return at, at
    below = np.flatnonzero(~mask[:at])
    above = np.flatnonzero(~mask[at:])
    return (int(below[-1]) + 1 if below.size else 0), (
        at + int(above[0]) if above.size else 0x10000
    )


def evaluate(trace, i, var, values, span):  # pylint: disable=too-many-locals
    """(get, valid): record `i` of `trace` run on each of `values` for location `var`, its
    other inputs as observed; ``get(loc)`` the values it leaves at `loc`, `valid` where every
    table it indexes stays in the :func:`extent` of `span` its seen entry is in. Raises
    :class:`Unsupported`."""
    pc, code, loads, vals, _, _, smc = trace.records[i]
    rec, dummy = lifted(pc, code)
    n = len(values)
    regs = dict(zip(range(4), trace.regs[i][:4]))
    regs.update((OFFSET[f], trace.regs[i][4] >> b & 1) for f, b in FLAGS.items())
    regs = {k: np.full(n, v, np.int64) for k, v in regs.items()}
    if isinstance(var, str):
        regs[OFFSET[var]] = values
    mem = trace.mem.astype(np.int64)
    mem[list(loads)] = vals
    temps, stored, valid = {}, [], np.ones(n, bool)
    operand = {(pc + k) & 0xFFFF: k for k in smc}

    def const(v, at):
        offs, how = rec["prov"]["ops"].get(at, ((), None))
        k = operand.get(var)
        if k is None or k not in offs:
            return np.full(n, v, np.int64)
        if how == "id":
            return values
        if how == "word":
            return values << (8 * (k - 1)) | code[3 - k] << (8 * (2 - k))
        raise Unsupported(f"operand form {how}")

    def get(vn, at):
        space, off, _ = vn
        if space == "c":
            return const(off, at)
        return (temps if space == "u" else regs)[off]

    def load(addr):
        nonlocal valid
        if np.unique(addr).size > 1:
            seen = [a for a in loads if (addr == a).any()]
            lo, hi = extent(span, seen[0]) if seen else (0, 0)
            valid = valid & (addr >= lo) & (addr < hi)
        got = mem[addr]
        for s_addr, s_val in stored:
            got = np.where(addr == s_addr, s_val, got)
        return np.where(addr == var, values, got) if isinstance(var, int) else got

    for k, (mn, dst, ins) in enumerate(rec["ops"]):
        if k in dummy:
            continue
        if mn == "STORE":
            stored.append((get(ins[0], (k, 0)) & 0xFFFF, get(ins[1], (k, 1))))
            continue
        args = [get(vn, (k, j)) for j, vn in enumerate(ins)]
        if mn == "LOAD":
            got = load(args[0] & 0xFFFF)
        elif mn in ("COPY", "INT_ZEXT"):
            got = args[0]
        elif mn == "INT_CARRY":
            got = (args[0] + args[1]) >> (8 * ins[0][2]) & 1
        elif mn in _BINARY:
            got = _BINARY[mn](args[0], args[1]).astype(np.int64)
        else:
            raise Unsupported(mn)
        (temps if dst[0] == "u" else regs)[dst[1]] = got & ((1 << (8 * dst[2])) - 1)

    def value(loc):
        if isinstance(loc, str):
            return regs[OFFSET[loc]]
        got = mem[np.full(n, loc)]
        for s_addr, s_val in stored:
            got = np.where(s_addr == loc, s_val, got)
        return got

    return value, valid
