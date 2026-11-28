"""The code of play behind branches a song takes one way, run by forcing each branch.

forced.py PSID... [--json PATH]: from play's certified facts, each one-way conditional branch is
stopped at in a call that runs it and resumed on its other side until the call returns; the
branches that run exposes are forced in turn (docs/forced.md).
"""

import argparse
import json
import pathlib
import time
from dataclasses import dataclass

import numpy as np
from jennings.coverage import certificate as V
from jennings.coverage import components as C
from jennings.coverage.cfg import LEN, instruction_bytes
from jennings.opcodes import OPCODES
from tqdm import tqdm

import liftcheck
import sidtrace
import transliterate

#: The calls a certificate may cover.
LIMIT = 2_000_000
#: The forced branches one run may chain.
DEPTH = 8
#: The conditional branch opcodes.
BRANCH = [op for op in range(256) if OPCODES[op][1] == "rel"]
#: The I/O range as jennings takes ranges: every load of it is an input, a byte supplied
#: from outside.
IO = ((C.IO.start, C.IO.stop),)
#: The I/O addresses.
INPUTS = np.arange(C.IO.start, C.IO.stop, dtype=np.int64)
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


def _registers():
    """int64 [4096]: the register each I/O address reads, mirrors alike: the VIC's every
    ``$40``, the SID's every ``$20``, each CIA's every ``$10``; colour RAM and the expansion
    pages as they stand."""
    a = INPUTS.copy()
    for lo, hi, mask in ((0xD000, 0xD400, 0x3F), (0xD400, 0xD800, 0x1F)):
        sel = (a >= lo) & (a < hi)
        a[sel] = lo | a[sel] & mask
    cia = (a >= 0xDC00) & (a < 0xDE00)
    a[cia] = a[cia] & 0xFF00 | a[cia] & 0x0F
    return a


#: The register of each I/O address, indexed from ``$D000``.
REGISTER = _registers()


def register(addr):
    """The register I/O address `addr` reads."""
    return int(REGISTER[addr - C.IO.start])


class Uncertified(RuntimeError):
    """Play of a tune has no verified certificate."""


class Dependent(Uncertified):
    """Play's certificate is refused: a hardware read steers more than hardware writes;
    `sites` holds jennings' ``Dependent`` of each read site, ``detail`` its words."""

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
                "register": register(d.address),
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


def hardware(facts=(), error=None):
    """The hardware outcome of certificates whose `facts` (as :func:`proven` fills them)
    or refusal `error` are given: ``none`` (no load of I/O), ``independent`` (loads, the
    ``reads`` sites, reaching only hardware writes) or ``dependent`` (its sites)."""
    if isinstance(error, Dependent):
        return {"hardware": "dependent", "dependent": error.json()}
    if error is not None:
        return {}
    reads = sorted({tuple(r) for f in facts for r in f.get("reads", ())})
    return {
        "hardware": "independent" if reads else "none",
        "reads": [list(r) for r in reads],
    }


def says_hardware(r):
    """The words of report `r`'s hardware outcome, empty where it has none."""
    kind = r.get("hardware")
    if kind == "none":
        return "no hardware load"
    if kind == "independent":
        sites = " ".join(f"${pc:04X}:${a:04X}" for pc, a in r["reads"])
        return f"input-independent, reads {sites}"
    if kind == "dependent":
        return "input-dependent: " + "; ".join(
            f"${d['pc']:04X}:${d['address']:04X} steers {d['steers']}"
            for d in r["dependent"]
        )
    return ""


class Inputs:
    """The values reads of I/O return: the k-th read of a register (:func:`register`,
    mirrors alike) is ``script[(register, k)]``, else the register's byte in `image` (the
    RAM of the machine first attached)."""

    def __init__(self, script=(), counts=(), image=None):
        self.script, self.counts, self.image = dict(script), dict(counts), image
        self.reads = []

    def attach(self, m):
        """Answer machine `m`'s input reads from here; `m` returned."""
        if self.image is None:
            self.image = bytes(m.memory)
        m.memory.subscribe_to_read(range(C.IO.start, C.IO.stop), self.read)
        return m

    def read(self, addr):
        """The value read `addr` returns, logged ``(address, register, k, value)``."""
        reg = register(addr)
        k = self.counts.get(reg, 0)
        self.counts[reg] = k + 1
        value = self.script.get((reg, k), self.image[reg])
        self.reads.append((addr, reg, k, value))
        return value

    def at(self):
        """A fresh :class:`Inputs` of the same script and image, counting on from here."""
        return Inputs(self.script, self.counts, self.image)


@dataclass(frozen=True)
class Code:
    """Where runs may execute: instruction bytes within `allowed`, no start inside another
    instruction of the run or of the `known` starts; an instruction whose opcode byte is
    `stored` has no fixed extent."""

    allowed: np.ndarray
    known: np.ndarray = None
    stored: np.ndarray = None

    def fault(self, mem, pcs):
        """The rule the instruction starts `pcs` run over `mem` break, None where none."""
        mem = np.frombuffer(bytes(mem), np.uint8)
        new = np.zeros(0x10000, bool)
        new[np.asarray(pcs, np.int64)] = True
        out = np.flatnonzero(instruction_bytes(mem, new) & ~self.allowed)
        if out.size:
            return f"runs ${out[0]:04X}, outside the code"
        old = np.zeros(0x10000, bool) if self.known is None else self.known
        fixed = np.ones(0x10000, bool) if self.stored is None else ~self.stored
        new &= ~old
        bad = np.flatnonzero(
            new & inside(mem, (new | old) & fixed) | old & inside(mem, new & fixed)
        )
        return f"starts ${bad[0]:04X} inside another instruction" if bad.size else None


def gaps(keys, mem):
    """{branch: its successor, the first where several} of the conditional branches of `mem`
    that the edge `keys` (``pc << 16 | next``) show taking one side only: never falling
    through, or never branching (to any target, its operand stored or not)."""
    src, nxt = keys >> 16, keys & 0xFFFF
    cond = np.isin(mem[src], BRANCH)
    src, nxt = src[cond], nxt[cond]
    fall = nxt == (src + 2) & 0xFFFF
    one = np.setxor1d(src[fall], src[~fall])
    pcs, first = np.unique(src, return_index=True)
    sel = np.isin(pcs, one)
    return dict(zip(pcs[sel].tolist(), nxt[first[sel]].tolist()))


def instructions(keys):
    """The instruction addresses of edge keys `keys`, ascending."""
    keys = np.asarray(keys, np.int64)
    return np.unique(np.concatenate([keys >> 16, keys & 0xFFFF]))


def inside(mem, mask):
    """bool [65536]: the bytes after the first of each instruction starting where `mask`
    is set, wrapping at ``$FFFF``."""
    pcs = np.flatnonzero(mask)
    n = LEN[mem[pcs]]
    out = np.zeros(0x10000, bool)
    for k in (1, 2):
        out[(pcs[n > k] + k) & 0xFFFF] = True
    return out


def starts(keys):
    """bool [65536]: the instruction addresses of edge keys `keys`."""
    out = np.zeros(0x10000, bool)
    out[instructions(keys)] = True
    return out


def other_side(mem, pc, nxt):
    """The successor of the conditional branch at `pc` that is not `nxt`."""
    off = int(mem[pc + 1])
    target = (pc + 2 + (off - 256 if off > 127 else off)) & 0xFFFF
    return target if nxt == (pc + 2) & 0xFFFF else (pc + 2) & 0xFFFF


def proven(
    image, play, volatile, stores=None, *, log=None, timing=None
):  # pylint: disable=too-many-locals
    """(edge keys, {pc: first call running it}, song data bool [65536]) play's verified
    certificate proves from `image`, every load of I/O an input (song data: loaded, never
    stored, no instruction's); `stores` gets the bytes stored, `log` its :func:`access_keys`,
    `timing` ``{calls, seconds, reads}``. Raises :class:`Uncertified` where none is had.
    """
    exclude = [(C.STACK.start, C.STACK.stop), *volatile]
    start = time.time()
    cert = V.certify(
        image, play, LIMIT, max_cycles=sidtrace.MAX_CYCLES, exclude=exclude, inputs=IO
    )
    facts = {"calls": int(cert.calls), "seconds": round(time.time() - start, 2)}
    if timing is not None:
        timing.append(facts)
    if isinstance(cert, V.Open):
        raise Uncertified(
            f"play at ${play:04X} has no cover point within {LIMIT} calls"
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
    facts["reads"] = [list(r) for r in cert.reads]
    e = np.asarray(sorted(map(tuple, cert.edges)), np.int64).reshape(-1, 2)
    calls = C.Calls(image, play, max_cycles=sidtrace.MAX_CYCLES).run(cert.calls)
    seen, at = calls.seen("edges", cert.calls)
    pcs, where = np.unique(seen.astype(np.int64) >> 16, return_index=True)
    loaded, stored, ran = (np.zeros(0x10000, bool) for _ in range(3))
    for (_, kind), addrs in cert.accesses.items():
        (stored if kind == C.STORE else loaded)[list(addrs)] = True
    ran[np.unique(e)] = True
    if stores is not None:
        stores |= stored
    if log is not None:
        log.append(access_keys(cert.accesses))
    code = instruction_bytes(np.frombuffer(image, np.uint8), ran)
    return (
        np.unique(e[:, 0] << 16 | e[:, 1]),
        dict(zip(pcs.tolist(), at[where].tolist())),
        loaded & ~stored & ~code,
    )


def access_keys(accesses):
    """The access keys ``pc << 17 | store << 16 | address`` of a certificate's accesses
    ``{(pc, kind): addresses}``, ascending."""
    out = [
        pc << 17 | (kind == C.STORE) << 16 | a
        for (pc, kind), addrs in accesses.items()
        for a in addrs
    ]
    return np.unique(np.asarray(out, np.int64))


def snapshots(image, play, calls):
    """{call: (memory, registers)} of play's machine before each of the ascending `calls`."""
    m, at, out = C.machine(image), 0, {}
    for call in tqdm(sorted(set(calls)), desc="advance", unit="call", mininterval=1):
        if call > at:
            m.trajectory(play, 0, sidtrace.MAX_CYCLES, call - at, [play])
            at = call
        out[call] = (bytes(m.memory), (m.a, m.x, m.y, m.sp, m.p))
    return out


def run(snapshot, play, chain, code):
    """Edge keys ``pc << 16 | next`` of one call of play from `snapshot`, each branch of
    `chain` (``(branch, other)``) resumed at its other side when reached, inputs as
    :class:`Inputs` answers them. None where a branch of the chain is not reached; False
    where the call does not return or breaks `code` (a :class:`Code` or its `allowed`).
    """
    memory, regs = snapshot
    code = code if isinstance(code, Code) else Code(code)
    m = Inputs().attach(C.machine(memory))
    m.a, m.x, m.y, m.sp, m.p = regs
    floor = m.sp - 1
    (first, other), rest = chain[0], chain[1:]
    if not m.run_to_rts_until(play, 0, [first], sidtrace.MAX_CYCLES) or m.pc != first:
        return None
    parts = []
    for branch, nxt in [*rest, (None, None)]:
        m.pc, parts = other, [*parts, np.asarray([first], np.int64)]
        stop = None if branch is None else [branch]
        reason, trace = m.run_until(sidtrace.MAX_CYCLES, stop, floor, trace=True)
        parts.append(np.asarray(trace.pc, np.int64))
        if branch is not None and reason != "pc":
            return None
        first, other = branch, nxt
    pcs = np.concatenate(parts)
    if reason != "sp" or code.fault(memory, pcs) is not None:
        return False
    return np.unique(pcs[:-1] << 16 | pcs[1:])


def force(image, play, code, known):  # pylint: disable=too-many-locals
    """(forced edge keys, runs kept, strays) of play from `image`, whose certificate proves
    ``(edges, first)`` `known`: each one-way branch not among `known[2]` (steps already
    forced) forced, to the fixed point or :data:`DEPTH` deep; `code` as :func:`run` takes it,
    its known starts those of the runs so far."""
    base, first, done = known
    code = code if isinstance(code, Code) else Code(code)
    mem = np.frombuffer(image, np.uint8)
    todo = [
        (first[pc], (step,))
        for pc, nxt in sorted(gaps(base, mem).items())
        if (step := (pc, other_side(mem, pc, nxt))) not in done
    ]
    done.update(chain[-1] for _, chain in todo)
    shots = snapshots(image, play, [call for call, _ in todo])
    seen, runs, strays = base, 0, set()
    while todo:
        work, todo = todo, []
        for call, chain in work:
            rule = Code(code.allowed, starts(seen), code.stored)
            got = run(shots[call], play, chain, rule)
            if got is None or got is False:
                strays |= {chain[-1]} if got is False else set()
                continue
            runs, seen = runs + 1, np.union1d(seen, got)
            ran = set((got >> 16).tolist())
            for pc, nxt in gaps(seen, mem).items() if len(chain) < DEPTH else ():
                step = (pc, other_side(mem, pc, nxt))
                if pc in ran and step not in done:
                    done.add(step)
                    todo.append((call, (*chain, step)))
    return np.setdiff1d(seen, base), runs, strays


def report(psid):  # pylint: disable=too-many-locals
    """The JSON-ready report of forcing play of `psid` over its song states: a branch is
    forced from the first state whose certificate has it one-way."""
    play, states = liftcheck.song_states(psid)
    load, _, _, body = sidtrace.psid_parts(psid)
    mem = np.frombuffer(states[0], np.uint8)
    stored, timing = np.zeros(0x10000, bool), []
    try:
        proofs = [
            proven(s, play, transliterate.VOLATILE, stored, timing=timing)
            for s in states
        ]
    except Uncertified as e:
        why = {"uncertified": str(e), **hardware(error=e)}
        return {"play": play, "states": len(states), **why}
    allowed = np.zeros(0x10000, bool)
    allowed[load : load + len(body)] = True
    for _, _, data in proofs:
        allowed &= ~data
    code = Code(allowed, None, stored)
    base = np.unique(np.concatenate([edges for edges, _, _ in proofs]))
    extra, runs, strays, done, start = (
        np.zeros(0, np.int64),
        0,
        set(),
        set(),
        time.time(),
    )
    for image, (edges, first, _) in zip(states, proofs):
        e, n, lost = force(image, play, code, (edges, first, done))
        extra, runs, strays = np.union1d(extra, e), runs + n, strays | lost
    both = np.union1d(base, np.setdiff1d(extra, base))

    return {
        "play": play,
        "states": len(states),
        "runs": runs,
        "instructions": [len(instructions(base)), len(instructions(both))],
        "one_way": [len(gaps(base, mem)), len(gaps(both, mem))],
        "forced_edges": [
            [int(k >> 16), int(k & 0xFFFF)] for k in np.setdiff1d(both, base)
        ],
        "strays": [list(step) for step in sorted(strays)],
        "left": sorted(gaps(both, mem)),
        "seconds": round(time.time() - start, 2),
        "certify": timing,
        **hardware(timing),
    }


def says_uncertified(name, r):
    """Print why the tune at `name` has no certificate where report `r` says, else its
    hardware outcome; whether it has none."""
    stem = pathlib.Path(name).stem
    if "uncertified" in r:
        print(f"{stem}: no certificate: {r['uncertified']}")
    elif "hardware" in r:
        print(f"{stem}: certified, {says_hardware(r)}")
    return "uncertified" in r


def main(argv=None):
    """Command line entry."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    ap.add_argument("psid", type=pathlib.Path, nargs="+")
    ap.add_argument("--json", type=pathlib.Path)
    args = ap.parse_args(argv)
    out = {str(p): report(p.read_bytes()) for p in args.psid}
    if args.json:
        args.json.write_text(json.dumps(out, indent=1), "utf-8")
    for name, r in out.items():
        if says_uncertified(name, r):
            continue
        left = " ".join(f"${pc:04X}" for pc in r["left"])
        print(
            f"{pathlib.Path(name).stem}: instructions {r['instructions'][0]} -> "
            f"{r['instructions'][1]}, one-way {r['one_way'][0]} -> {r['one_way'][1]}, "
            f"{r['runs']} forced runs in {r['seconds']} s, {len(r['strays'])} strayed; "
            f"left {left}; certify "
            + " ".join(f"{t['calls']} calls {t['seconds']} s" for t in r["certify"])
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
