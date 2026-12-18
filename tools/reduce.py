"""Reduce a PSID that shows a problem to a cheaper one that still shows it.

reduce.py PSID OUT.sid --test CMD [--metric] [--calls N] [--max-cycles N] [--mean-cycles N]
[--passes A,B] [--voices N] [--timeout S] [--seed N]; reduce.py PSID OUT.sid --replay
MANIFEST. `CMD` gets the candidate's path and exits 0 while the problem shows
(docs/reduce.md).
"""

import argparse
import hashlib
import json
import pathlib
import re
import shlex
import signal
import subprocess
import sys
import dataclasses
from dataclasses import dataclass, replace
from typing import NamedTuple

import numpy as np
from awhbitahl import components, memo
from cloudchaymber.flow.graph import instruction_bytes
from pypsid import SidHeader, parse_sid_header
from tqdm import tqdm
from vagrant_moses.memmap import VOLATILE

import reducepasses
import sidtrace
import transliterate

#: The calls of play from one start state a measurement runs at most.
CALLS = 1 << 18
#: The cycles one call of play may take.
MAX_CYCLES = 100_000
#: The cycles a call of play may take on average, a PAL frame's.
MEAN_CYCLES = 19656
#: The calls of play run first, each count a check of the average before more are run.
PROBES = (64, 2048)
#: The seconds one run of the test command may take.
TIMEOUT = 60.0
#: The line of the test's output that carries its metric.
METRIC = re.compile(r"^reduce-cost:\s*(-?\d+(?:\.\d+)?)\s*$", re.M)
#: The header fields a pass may change, by their manifest names.
FIELDS = ("init_address", "songs", "start_song")
#: The key bits of the native core's access log: ``pc << 17 | store << 16 | addr``.
STORE, ADDR = 1 << 16, 0xFFFF


class Cost(NamedTuple):
    """What a reduction minimises, compared in field order: the test's `metric` (0 without
    one), play's `calls` to the whole state's repeat summed over the start states (the cap
    plus one where open), the image bytes play `touched`, the image's byte sum and size.
    """

    metric: float
    calls: int
    touched: int
    weight: int
    size: int


@dataclass(frozen=True)
class Caps:
    """The bounds of one measurement: `calls` of play per start state, `max_cycles` each,
    and `mean_cycles` a call on average over each of :data:`PROBES` calls and over all.
    """

    calls: int = CALLS
    max_cycles: int = MAX_CYCLES
    mean_cycles: int = MEAN_CYCLES


@dataclass(frozen=True)
class Tune:
    """A PSID as passes edit it: its parsed `head`, the `lead` bytes between header and
    image (the embedded load address) and the `image` loaded at `load`."""

    head: SidHeader
    lead: bytes
    image: bytes

    @classmethod
    def parse(cls, psid):
        """The tune of PSID file bytes `psid`."""
        head = parse_sid_header(psid)
        return cls(
            head, psid[head.data_offset : head.data_start], psid[head.data_start :]
        )

    @property
    def load(self):
        """The address the image loads at."""
        return self.head.real_load_address

    def sid(self):
        """The PSID file bytes."""
        return self.head.to_bytes() + self.lead + self.image

    def poke(self, edits):
        """The tune with `edits` ``(address, value)`` applied to its image."""
        image = bytearray(self.image)
        for addr, value in edits:
            image[addr - self.load] = value
        return replace(self, image=bytes(image))

    def span(self):
        """bool [65536]: the addresses the image holds."""
        out = np.zeros(0x10000, bool)
        out[self.load : self.load + len(self.image)] = True
        return out


@dataclass(frozen=True)
class Run:  # pylint: disable=too-many-instance-attributes
    """One measurement of a tune: `calls` and `closed` as :class:`Cost` counts them, the
    start `states` and `play`'s entry, play's access `keys` and executed `starts` from every
    state, bool [65536] `loads`, `stores` and `code` of play, `init` of the bytes init
    touches and `init_stores` of those it writes, and `mem` the first state."""

    calls: int
    closed: bool
    states: tuple
    play: int
    keys: np.ndarray
    starts: np.ndarray
    loads: np.ndarray
    stores: np.ndarray
    code: np.ndarray
    init: np.ndarray
    init_stores: np.ndarray
    mem: np.ndarray

    @property
    def touched(self):
        """bool [65536]: the bytes play loads, stores or executes."""
        return self.loads | self.stores | self.code

    def site_loads(self):
        """{pc: ascending addresses} of each instruction of play that loads."""
        keys = self.keys[self.keys & STORE == 0]
        pcs, addrs = keys >> 17, keys & ADDR
        cuts = np.flatnonzero(np.diff(pcs)) + 1
        return {
            int(p[0]): a
            for p, a in zip(np.split(pcs, cuts), np.split(addrs, cuts))
            if p.size
        }


def mask(addrs):
    """bool [65536] set at `addrs`."""
    out = np.zeros(0x10000, bool)
    out[np.asarray(addrs, np.int64)] = True
    return out


def init_masks(traces, boot):
    """bool [65536] ``(touched, stored)`` of init's runs `traces` (`c64_init`'s) on `boot`."""
    touched, stored = np.zeros(0x10000, bool), np.zeros(0x10000, bool)
    ram = np.frombuffer(bytes(boot), np.uint8)
    for pcs, log in traces:
        touched |= instruction_bytes(ram, mask(pcs)) | mask(log & ADDR)
        stored |= mask(log[log & STORE != 0] & ADDR)
    return touched, stored


def orbit(state, play, caps, cells, spans):
    """``(end, calls, accesses, edges)`` of play's orbit from `state` within `caps`
    (``memo.orbit`` over `cells`, `spans` volatile), run over each of :data:`PROBES` calls
    first; None where a run's calls take more than the mean cycle cap."""
    for limit in (*(n for n in PROBES if n < caps.calls), caps.calls):
        mpu = components.machine(state)
        end, n, acc, edges, _ = memo.orbit(
            mpu, play, 0, caps.max_cycles, limit, cells=cells, volatile=spans
        )
        if mpu.processorCycles > caps.mean_cycles * min(int(n), limit):
            return None
        if end != "open":
            break
    return end, int(n), acc, edges


def orbits(states, play, caps):
    """``(calls, closed, keys, edges)`` of play's orbit from each of `states` within `caps`,
    the access and edge keys united; None where a call jams, loads a volatile address or
    does not return within the cycle cap, or :func:`orbit` gives None."""
    spans = [range(lo, hi) for lo, hi in VOLATILE]
    cells = memo.state_cells(keep=(range(0x10000),), volatile=spans)
    calls, closed, keys, edges = 0, True, [], []
    for state in states:
        got = orbit(state, play, caps, cells, spans)
        if got is None or got[0] not in ("closed", "open"):
            return None
        end, n, acc, edge = got
        closed &= end == "closed"
        calls += n if end == "closed" else caps.calls + 1
        keys.append(np.asarray(acc, np.uint64).astype(np.int64))
        edges.append(np.asarray(edge, np.uint64).astype(np.int64))
    return calls, closed, np.unique(np.concatenate(keys)), np.concatenate(edges)


def measure(tune, caps):
    """The :class:`Run` of `tune` within `caps`: init per song, then play's orbit from each
    distinct state it leaves; None where init fails or :func:`orbits` gives None."""
    psid, traces = tune.sid(), []
    try:
        states = transliterate.song_states(psid, trace=traces)
        boot = sidtrace.boot_ram(psid)
    except (ValueError, RuntimeError, IndexError, KeyError):
        return None
    play = tune.head.play_address
    distinct = tuple(dict.fromkeys(s.memory for s in states))
    got = orbits(distinct, play, caps)
    if got is None:
        return None
    calls, closed, keys, edges = got
    starts = np.unique(np.concatenate([edges >> 16, edges & ADDR, [play]]))
    mem = np.frombuffer(distinct[0], np.uint8)
    init, init_stores = init_masks(traces, boot)
    return Run(
        calls=calls,
        closed=closed,
        states=distinct,
        play=play,
        keys=keys,
        starts=starts,
        loads=mask(keys[keys & STORE == 0] & ADDR),
        stores=mask(keys[keys & STORE != 0] & ADDR),
        code=instruction_bytes(mem, mask(starts)),
        init=init,
        init_stores=init_stores,
        mem=mem,
    )


def cost(tune, run, metric=0.0):
    """The :class:`Cost` of `tune` measured as `run`, with the test's `metric`."""
    image = np.frombuffer(tune.image, np.uint8)
    touched = int((run.touched & tune.span()).sum())
    return Cost(metric, run.calls, touched, int(image.sum(dtype=np.int64)), len(image))


def changes(old, new):
    """The manifest record of `old` becoming `new` (:class:`Tune`): ``header`` {field:
    [old, new]} and ``bytes`` [address, old, new], None for a byte one image lacks."""
    head = {
        f: [getattr(old.head, f), getattr(new.head, f)]
        for f in FIELDS
        if getattr(old.head, f) != getattr(new.head, f)
    }
    a, b = (np.frombuffer(t.image, np.uint8).astype(np.int64) for t in (old, new))
    n = max(len(a), len(b))
    a, b = (np.pad(x, (0, n - len(x)), constant_values=-1) for x in (a, b))
    at = np.flatnonzero(a != b)
    rows = np.stack([at + old.load, a[at], b[at]], axis=1).tolist()
    return {"header": head, "bytes": [[None if v < 0 else v for v in r] for r in rows]}


def replay(tune, manifest):
    """`tune` with every accepted change of `manifest` (:meth:`Reducer.manifest`) applied
    in order; ValueError where a byte or field does not hold the old value recorded."""
    for step in manifest["accepted"]:
        image = dict(enumerate(tune.image))
        for addr, old, new in step["bytes"]:
            i = addr - tune.load
            if image.get(i) != old:
                raise ValueError(f"${addr:04X} holds {image.get(i)}, not {old}")
            image[i] = new
        fields = {}
        for name, (old, new) in step["header"].items():
            if getattr(tune.head, name) != old:
                raise ValueError(f"{name} is {getattr(tune.head, name)}, not {old}")
            fields[name] = new
        body = bytes(v for _, v in sorted(image.items()) if v is not None)
        tune = replace(tune, head=tune.head.replace(**fields), image=body)
    return tune


class Test:  # pylint: disable=too-few-public-methods
    """The interestingness test: `command` run by the shell on a candidate written to
    `work`, its path in place of ``{}`` or appended; `timeout` seconds end a run as failed.
    """

    def __init__(self, command, work, timeout=TIMEOUT):
        self.command, self.timeout, self.runs = command, timeout, 0
        self.path = pathlib.Path(work) / "candidate.sid"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, psid):
        """(whether the test exits 0 on `psid`, its ``reduce-cost`` metric or None)."""
        self.path.write_bytes(psid)
        quoted = shlex.quote(str(self.path))
        has = "{}" in self.command
        line = self.command.replace("{}", quoted) if has else f"{self.command} {quoted}"
        self.runs += 1
        try:
            got = subprocess.run(
                line,
                shell=True,
                check=False,
                timeout=self.timeout,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return False, None
        found = METRIC.findall(got.stdout.decode("utf-8", "replace"))
        return got.returncode == 0, float(found[-1]) if found else None


class Reducer:  # pylint: disable=too-many-instance-attributes
    """A reduction in progress: the `current` tune with its `run` and `cost`, and the
    `accepted` changes that led to it from the tune it started with."""

    # pylint: disable-next=too-many-arguments
    def __init__(
        self, tune, test, caps=Caps(), *, metric=False, seed=0, voices=3, progress=None
    ):
        self.test, self.caps, self.metric, self.seed = test, caps, metric, seed
        self.voices, self.progress = voices, progress
        self.rng = np.random.default_rng(seed)
        self.current, self.run = tune, measure(tune, caps)
        if self.run is None:
            raise ValueError("the tune does not run within the caps")
        ok, value = test(tune.sid())
        if not ok:
            raise ValueError("the test fails on the tune")
        if metric and value is None:
            raise ValueError("the test prints no reduce-cost")
        self.cost = cost(tune, self.run, value if metric else 0.0)
        self.first, self.accepted, self.tried = self.cost, [], 0
        self.seen, self.name = {hashlib.sha256(tune.sid()).digest()}, ""

    def attempt(self, tune):
        """Whether candidate `tune` becomes the current one: it is new, runs within the
        caps, costs less and the test passes on it. Without a metric the test only runs on
        a candidate that already costs less."""
        psid = tune.sid()
        key = hashlib.sha256(psid).digest()
        if key in self.seen:
            return False
        self.seen.add(key)
        self.tried += 1
        got = self._judge(tune, psid)
        if got is not None:
            step = {
                "pass": self.name,
                "cost": list(got[1]),
                **changes(self.current, tune),
            }
            self.accepted.append(step)
            self.current, (self.run, self.cost) = tune, got
        if self.progress is not None:
            self.progress.update(1)
            self.progress.set_postfix_str(
                f"{self.name} accepted={len(self.accepted)} calls={self.cost.calls} "
                f"touched={self.cost.touched} metric={self.cost.metric:g}"
            )
        return got is not None

    def _judge(self, tune, psid):
        """(run, cost) of an acceptable candidate, else None."""
        run = measure(tune, self.caps)
        if run is None:
            return None
        new = cost(tune, run, self.cost.metric)
        if not self.metric and not new < self.cost:
            return None
        ok, value = self.test(psid)
        if not ok or (self.metric and value is None):
            return None
        new = new._replace(metric=value) if self.metric else new
        return (run, new) if new < self.cost else None

    def apply(self, atoms):
        """The current tune with `atoms` applied: a :class:`Tune` atom replaces it, an atom
        of ``(address, value)`` edits pokes it."""
        tune = self.current
        for atom in atoms:
            tune = atom if isinstance(atom, Tune) else tune.poke(atom)
        return tune

    def search(self, proposal):
        """Try `proposal` (:class:`reducepasses.Proposal`) by its mode; whether any of its
        atoms was accepted."""
        mode, atoms = proposal.mode, list(proposal.atoms)
        if not atoms:
            return False
        if mode == reducepasses.SUBSET:
            if self.seed:
                atoms = [atoms[i] for i in self.rng.permutation(len(atoms))]
            return self._subset(atoms, proposal.grain)
        if mode == reducepasses.FIRST:
            return any(self.attempt(self.apply([a])) for a in atoms)
        return self._bisect(atoms)

    def _subset(self, atoms, grain=1):
        """Delta debugging over independent `atoms`: a chunk is accepted whole or halved,
        down to `grain` atoms."""
        queue, found = [atoms], False
        while queue:
            chunk = queue.pop(0)
            if self.attempt(self.apply(chunk)):
                found = True
            elif len(chunk) > max(1, grain):
                mid = len(chunk) // 2
                queue[:0] = [chunk[:mid], chunk[mid:]]
        return found

    def _bisect(self, atoms):
        """The first accepted of `atoms`, ordered from the largest reduction to the
        smallest, taking acceptance for monotone in that order."""
        if self.attempt(self.apply([atoms[0]])):
            return True
        lo, hi, found = 0, len(atoms), False
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.attempt(self.apply([atoms[mid]])):
                hi, found = mid, True
            else:
                lo = mid
        return found

    def reduce(self, names):
        """Run the passes `names` (keys of :data:`reducepasses.PASSES`) in order, again
        and again until a round accepts nothing; the reduced tune."""
        while True:
            before = len(self.accepted)
            for name in names:
                self.name = name
                for proposal in reducepasses.PASSES[name](self):
                    self.search(proposal)
            if len(self.accepted) == before:
                return self.current

    def manifest(self, source, names):
        """The JSON-ready record of the reduction of the PSID at path `source`."""
        return {
            "input": str(source),
            "test": self.test.command,
            "metric": self.metric,
            "seed": self.seed,
            "voices": self.voices,
            "caps": dataclasses.asdict(self.caps),
            "passes": list(names),
            "before": self.first._asdict(),
            "after": self.cost._asdict(),
            "closed": self.run.closed,
            "candidates": self.tried,
            "tests": self.test.runs,
            "sha256": hashlib.sha256(self.current.sid()).hexdigest(),
            "accepted": self.accepted,
        }


def parser():
    """The command line."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("psid", type=pathlib.Path)
    p.add_argument(
        "out", type=pathlib.Path, help="the reduced PSID; its manifest beside it"
    )
    p.add_argument("--test", help="shell command: exits 0 while the problem shows")
    p.add_argument(
        "--metric", action="store_true", help="minimise the test's reduce-cost first"
    )
    p.add_argument(
        "--calls", type=int, default=CALLS, help="calls of play per start state"
    )
    p.add_argument("--max-cycles", type=int, default=MAX_CYCLES, help="cycles per call")
    p.add_argument(
        "--mean-cycles",
        type=int,
        default=MEAN_CYCLES,
        help="cycles per call on average",
    )
    p.add_argument("--passes", default=",".join(reducepasses.DEFAULT))
    p.add_argument("--voices", type=int, default=3)
    p.add_argument(
        "--timeout", type=float, default=TIMEOUT, help="seconds per test run"
    )
    p.add_argument("--seed", type=int, default=0, help="nonzero: shuffle subset orders")
    p.add_argument(
        "--replay", type=pathlib.Path, help="apply a manifest's changes instead"
    )
    return p


def main(argv=None):
    """Reduce or replay as the command line says; the exit status."""
    args = parser().parse_args(argv)
    tune = Tune.parse(args.psid.read_bytes())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.replay:
        got = replay(tune, json.loads(args.replay.read_text("utf-8")))
        args.out.write_bytes(got.sid())
        return 0
    names = [n for n in args.passes.split(",") if n]
    unknown = sorted(set(names) - set(reducepasses.PASSES))
    if unknown or not args.test:
        print(
            f"unknown passes {unknown}" if unknown else "--test is required",
            file=sys.stderr,
        )
        return 2
    test = Test(args.test, args.out.with_suffix(".work"), args.timeout)
    caps, stopped = Caps(args.calls, args.max_cycles, args.mean_cycles), False
    with tqdm(unit="cand", desc="reduce") as progress:
        try:
            reducer = Reducer(
                tune,
                test,
                caps,
                metric=args.metric,
                seed=args.seed,
                voices=args.voices,
                progress=progress,
            )
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            reducer.reduce(names)
        except KeyboardInterrupt:
            stopped = True
    args.out.write_bytes(reducer.current.sid())
    record = {**reducer.manifest(args.psid, names), "interrupted": stopped}
    args.out.with_suffix(".json").write_text(
        json.dumps(record, indent=1) + "\n", "utf-8"
    )
    print(
        f"{args.out}: {reducer.first} -> {reducer.cost}, {len(reducer.accepted)} changes"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
