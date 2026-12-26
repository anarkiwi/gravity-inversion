"""Translate a SID player into C, using a timed machine for interrupt-driven tunes.

Writes the player as deity-informant's translation units (the state's, each entry's, the
shared functions') and the C64 host (`tune_init`/`tune_play` for c64/driver.c) as its own unit
into OUT_DIR, with the song data in the header. Init runs once per song on sidtrace's C64
(`c64_init`, `song_states`) and is not translated: play is lifted once from every state it
leaves, with play's run facts from those states certified (`play_facts`, over the calls
`play_scope` holds) as the lift's proof, into one set of units, a header per song and a
prologue (`cgen_init`) replaying init's I/O; each song builds with its own header (`song_build`).
Songs whose calls run different players (`players`) are lifted apart, a set of units each.
"""

import argparse
import functools
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
from dataclasses import dataclass, replace
from tempfile import TemporaryDirectory

from awhbitahl import observe, provenance, runfacts, synth
from awhbitahl.entry import entered, stub
from cloudchaymber import isa, masks
from cloudchaymber.flow.semantics import REGISTERS, role
from darc_cyty import cells
from deity_informant import cgen
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
import reading
from pysidtracker.emu import observe_data_access, sync_ram, wire_mpu
from pysidtracker.poweron import psid_play_bank
from pypsid import parse_sid_header
from levytayshun.cgen import ENTRIES, HOST_REPLAYED, SENSITIVE, TRAP
from levytayshun.devices import MODEL
from vagrant_moses.memmap import VOLATILE

import interrupt_lift
import interrupt_play
import runscope
import underlay
from answers import io_mapped
from sidtrace import (
    MAX_CYCLES,
    boot_ram,
    default_song,
    header_model,
    init_entry,
    overrun_remap,
    play_entry,
    played,
    psid_parts,
)

DRIVER = pathlib.Path(__file__).resolve().parent.parent / "c64"
#: The write bit of a key of jennings' access log (``pc << 17 | write << 16 | addr``).
STORE = np.uint64(1 << 16)
#: The windows ROM is read through, each with the `$01` bits that all set map it in.
ROMS = {range(0xA000, 0xC000): 3, range(0xE000, 0x10000): 2}
#: The CPU port.
PORT = 1
#: Each flag's bit of the status byte, by the name :mod:`cloudchaymber.flow.semantics` gives it.
FLAGS = {REGISTERS[i]: bit for i, bit in isa.STATUS_BITS}
#: The stack page.
STACK = range(0x100, 0x200)
#: The prototypes of the entries the host calls: init replayed, play called with ``A = 0``.
PROTOS = f"void {ENTRIES[0]}(void);\nvoid {ENTRIES[1]}(uint8_t a{{status}});\n"


def c64_init(
    mem, pc, a, sid_model="6581", trace=None, *, returns=True, entry=None
):  # pylint: disable=too-many-arguments,too-many-locals
    """Init machine: init at ``pc`` with ``A = a`` and the other registers `entry` gives for
    it (`init_entry`'s; 0 without one) on sidtrace's C64 (its `sid_model`
    SID answers hardware probes), ``mem`` left as init leaves it; (volatile writes, addresses
    stored), from the core's access log, which with its instruction starts `trace` (a list)
    gets as ``(pcs, access keys)``; only volatile and stack page writes reach Python. A volatile
    address holds the RAM below the device, which a write to the device leaves as it is.
    Unproven where an init that is to return (`returns`) does not."""
    io, stored, below = [], set(), bytearray(mem)

    def on_write(addr, value):
        if STACK.start <= addr < STACK.stop:
            stored.add(addr)
        elif io_mapped(mpu.memory[0], mpu.memory[1]):
            io.append((addr, value))
        else:
            below[addr] = value

    mpu, _ = wire_mpu(mem, sid_model=sid_model)
    if entry is not None:
        _, mpu.x, mpu.y, mpu.p = entry(a)
    writes = [STACK, *(range(lo, hi) for lo, hi in VOLATILE)]
    observe_data_access(mpu, on_write=on_write, writes=writes)
    sp, limit = mpu.sp, provenance.MAX_CYCLES if returns else MAX_CYCLES
    ran, log = mpu.run_to_rts_accesses(pc, a, limit)
    if returns and mpu.sp < sp:
        raise runfacts.Unproven(f"init does not return within {limit} cycles")
    sync_ram(mpu)
    for addr, _ in io:
        mem[addr] = below[addr]
    log = np.asarray(log, np.uint64)
    if trace is not None:
        trace.append((np.asarray(ran.pc, np.int64), log.astype(np.int64)))
    return io, stored | set((log[log & STORE != 0] & 0xFFFF).tolist())


def song_states(psid, songs=None, trace=None):
    """The :class:`~awhbitahl.provenance.State` init leaves on sidtrace's C64
    (`c64_init` on the header's SID model) for each of 0-based `songs` (default every song of
    `psid`) from its boot RAM, labelled by song, `$01` the bank the PSID driver sets around
    play; `trace` as `c64_init`'s, one entry per distinct song, ascending."""
    _, init, play, _ = psid_parts(psid)
    songs = range(parse_sid_header(psid).songs) if songs is None else songs
    if not songs:
        return []
    machine = functools.partial(
        c64_init,
        sid_model=header_model(psid),
        trace=trace,
        returns=bool(play),
        entry=functools.partial(init_entry, psid) if play else None,
    )
    got = provenance.starts(bytes(boot_ram(psid)), init, VOLATILE, songs, machine)
    bank = bytes([psid_play_bank(play or init)])
    by = {s.label: replace(s, memory=s.memory[:1] + bank + s.memory[2:]) for s in got}
    return [by[song] for song in songs]


def device_spans(states, play, scope):
    """:data:`VOLATILE` less the addresses that the calls of `play` from `states` over `scope`
    reach only while the 6510 port maps RAM there: that RAM is memory as any other. All of it
    where `scope` is every call."""
    images, held = distinct(states, scope)
    if held.calls is None:
        return tuple(VOLATILE)
    ram, io = map(underlay.reached, underlay.sites(_runs(images, held, play)))
    return tuple((lo, lo + n) for lo, n in masks.runs(underlay.DEVICE & ~(ram & ~io)))


def _runs(images, held, play):
    """:func:`underlay.runs` of `play` from `images` over `held` (`distinct`'s)."""
    return underlay.runs(tuple(images), play, held.calls)


def overlaps(states, play, scope):
    """(the distinct images of `states`, their `underlay.runs`, the instructions of `play` over
    `scope` that use RAM at an address `device_spans` gives a device: `underlay.below`).
    """
    images, held = distinct(states, scope)
    ran = _runs(images, held, play)
    device = masks.mask(device_spans(states, play, scope))
    return images, ran, underlay.below(ran, device)


def separated(states, psid, play, scope, end):
    """(`states`, their `play_facts`, None), or where `play` uses both a device and the RAM
    below it, both of the same program with that RAM elsewhere and its
    :class:`underlay.Underlay`; `end` that of the loaded images."""
    refused = None
    if scope.calls is None:
        try:
            facts = play_facts(states, play, scope)
            if underlay.keeps_io([s.memory for s in states], facts, play):
                return states, facts, None
        except runfacts.Unproven as error:
            refused = error
    try:
        if refused:
            some = replace(scope, calls=(observe.FIRST,) * len(states))
            ran = _runs(*distinct(states, some), play)
            if not underlay.below(ran, underlay.DEVICE):
                raise refused
        images, ran, found = overlaps(states, play, scope)
    except runfacts.Unproven as error:
        raise refused or error from error
    if not found:
        return states, play_facts(states, play, scope), None
    insns = underlay.separable(images, ran, found)
    taken = [at for f in ran for at in f.accesses.values()]
    bases = {b for f in ran for got in f.bank_bases.values() for b, _ in got}
    used = taken_memory(states, psid, taken, bases, end)
    moved = underlay.place(insns, found, ran, used, end)
    added = moved.to().tolist()
    states = [
        replace(
            s,
            memory=moved.image(s.memory),
            stored=tuple(sorted({*(s.stored or ()), *added})),
        )
        for s in states
    ]
    if overlaps(states, play, scope)[2]:
        raise runfacts.Unproven("play finds the RAM below the devices by other runs")
    return states, play_facts(states, play, scope), moved


def play_facts(states, play, scope):
    """The certified run facts (:func:`awhbitahl.runfacts.certify`) of `play` called from
    each of `states` over `scope` (a :class:`runscope.Held`: `play_scope`), its devices at
    their `device_spans`; :class:`awhbitahl.runfacts.Unproven` where they are refused.
    """
    volatile = device_spans(states, play, scope)
    return runscope.certify([s.memory for s in states], play, volatile, scope)


def entry_reads(facts, states, play):
    """``(read, written)``: the registers, flags and :data:`PORT` that `play` called from
    `states` may read before it writes them, and those it writes, over the instructions and
    transfers `facts` ran."""
    ops = {}
    for q in facts.executed:
        held = {s.memory[q] for s in states}.union(facts.fetches.get(q, ()))
        ops[q] = [role(op) for op in held]
    before = {}
    for q, r in facts.edges:
        before.setdefault(r, []).append(q)
    live = {q: frozenset().union(*(r.reads for r in rs)) for q, rs in ops.items()}
    kept = {q: frozenset.intersection(*(r.writes for r in rs)) for q, rs in ops.items()}
    todo = list(live)
    while todo:
        q = todo.pop()
        for r in before.get(q, ()):
            more = live[r] | live[q] - kept[r]
            if more != live[r]:
                live[r] = more
                todo.append(r)
    port = [
        any(PORT in at for (_, w), at in facts.accesses.items() if w is s)
        for s in (False, True)
    ]
    read = live[play] | ({PORT} if port[0] and PORT not in facts.scratch else set())
    written = frozenset().union(*(r.writes for rs in ops.values() for r in rs))
    return read, written | ({PORT} if port[1] else set())


def taken_memory(states, psid, accesses, bases, end):
    """bool [65536]: what new code or data has to leave alone: the image loaded up to `end`,
    memory a bank setting hides, what init changed in `states`, the addresses of `accesses`
    (sets) and those an index takes `bases` to."""
    load, boot = psid_parts(psid)[0], np.frombuffer(bytes(boot_ram(psid)), np.uint8)
    used = np.zeros(0x10000, bool)
    for lo, hi in (
        (0, STACK.stop),
        (load, end),
        *((w.start, w.stop) for w in ROMS),
        *VOLATILE,
    ):
        used[lo:hi] = True
    for s in states:
        used |= np.frombuffer(s.memory, np.uint8) != boot
    for at in accesses:
        used[list(at)] = True
    used[np.add.outer(sorted(bases), np.arange(0x100)).astype(int) & 0xFFFF] = True
    return used


def entry_room(states, psid, facts, size):
    """The address of `size` bytes for play's entry stub: the first after the loaded image, else
    the last before it, that `taken_memory` leaves by the runs of `facts`: a store that may reach
    the stub leaves its code unknown to the proofs. By the image's place, so a tune at another
    address is lifted to the same code."""
    load, _, _, image = psid_parts(psid)
    end = load + len(image)
    bases = {b for got in (facts.bases or {}).values() for b, _ in got}
    used = taken_memory(states, psid, facts.accesses.values(), bases, end)
    free = np.flatnonzero(~sliding_window_view(used, size).any(axis=1))
    if not free.size:
        raise runfacts.Unproven("no memory is free for play's entry")
    after = np.searchsorted(free, end)
    return int(free[after] if after < free.size else free[-1])


def driven(states, psid, variants, scope, facts):
    """``(entry, states, facts)`` of play called from `states` as the PSID driver enters it
    (`play_entry`) at every call, `facts` its certified facts where each call starts with the
    registers and ``$01`` the last one left. Where those are all play reads (`entry_reads`),
    the three as given; else a stub in memory the tune leaves alone (`entry_room`) sets the
    driver's and jumps to play, and the entry is the stub's: what the facts certify, the lift
    reads and the C calls."""
    play = psid_parts(psid)[2]
    read, written = entry_reads(facts, states, play)
    read -= {"A", "SP"}
    if not read:
        return play, states, facts
    entries = []
    for s, n in zip(states, scope.calls or [None] * len(states)):
        raw, song = _source(psid, variants, s.label)
        entries.append(play_entry(raw, song, *([] if n is None else [n])))
    given = set()
    for regs, _ in entries:
        given |= {r for r, v in zip("XY", regs[1:]) if v}
        given |= {r for r, bit in FLAGS.items() if regs[3] >> bit & 1}
    if not read & (written | given):
        return play, states, facts
    codes = [
        bytes([0xA9, bank, 0x85, PORT] if PORT in read & written else [])
        + stub(play, regs)
        for regs, bank in entries
    ]
    at = entry_room(states, psid, facts, len(codes[0]))
    states = [
        replace(s, memory=entered(s.memory, at, code)) for s, code in zip(states, codes)
    ]
    facts = play_facts(states, at, scope)
    own = range(at, at + len(codes[0]))
    if any(
        q not in own and not a.isdisjoint(own) for (q, _), a in facts.accesses.items()
    ):
        raise runfacts.Unproven("play uses the bytes of its entry")
    return at, states, facts


def rom_view(states, play, scope, facts):
    """(`states`, their `play_facts`) as `play` reads them: the ROM of each window (`ROMS`) the
    start states' `$01` maps in and `facts` show play loading from, in place of the RAM below
    it. Both as given where play loads from no such window or stores to `$00`/`$01`;
    :class:`awhbitahl.runfacts.Unproven` where it loads an address of one it also stores to,
    as the store goes to the RAM."""

    def taken(store):
        return set().union(*(at for (_, s), at in facts.accesses.items() if s is store))

    bank = states[0].memory[1]
    shown = [w for w, bits in ROMS.items() if bank & bits == bits]
    if {0, 1} & taken(True) or not any(a in w for a in taken(False) for w in shown):
        return states, facts
    _, view = wire_mpu(bytearray(states[0].memory))
    images = {}
    for s in states:
        image = images[s.memory] = bytearray(s.memory)
        for w in shown:
            image[w.start : w.stop] = bytes(view[a] for a in w)
    states = [replace(s, memory=bytes(images[s.memory])) for s in states]
    facts = play_facts(states, play, scope)
    if any(a in w for a in taken(False) & taken(True) for w in shown):
        raise runfacts.Unproven("play loads ROM over RAM it stores to")
    return states, facts


def called(psid, scope):
    """``(players, start states, scope held, certified facts)`` of the players a tune without
    a play address runs from its interrupts (:func:`interrupt_play.players`), each None where
    a song has none or they are refused, as one that loads a device is: what it answers is by
    the time, which only the timed translation keeps."""
    try:
        got, held = interrupt_play.players(psid, scope)
        states = interrupt_play.states(got)
        entry = got[states[0].label].entry
        facts = play_facts(states, entry, held)
        timed = masks.mask(device_spans(states, entry, held))
        for (pc, store), at in facts.accesses.items():
            if not store and timed[list(at)].any():
                raise runfacts.Unproven(
                    f"it loads a device at ${pc:04X}, timed as it is"
                )
        return got, states, held, facts
    except runfacts.Unproven as error:
        print(f"interrupt player refused: {error}", file=sys.stderr)
    return None, None, None, None


def _source(psid, variants, label):
    """PSID bytes and zero-based song of a lifted state's label."""
    return (variants[label[0]], label[1]) if isinstance(label, tuple) else (psid, label)


def play_header(info, psid, variants=()):
    """Set the status each song's play is entered with in its header and return the start
    song's, None where `info` is of another player."""
    for label, text in info["headers"].items():
        raw, song = _source(psid, variants, label)
        if played(raw):
            p = play_entry(raw, song)[0][3]
        else:
            p = interrupt_play.found(raw, song).registers[3]
        info["headers"][label] = text + f"\n#define CGEN_PLAY_P {p}\n"
    return info["headers"].get(default_song(psid))


def play_scope(states, psid, variants=(), scope=None):
    """The :class:`runscope.Held` of `scope` (a :class:`runscope.Asked`, None the default)
    for `states` (`song_states` of `psid`, a state labelled ``(i, song)`` the `i`-th of
    `variants`')."""
    of = [_source(psid, variants, s.label) for s in states]
    return runscope.held(scope, of)


def distinct(states, scope):
    """(the distinct images of `states`, ascending; `scope`, a :class:`runscope.Held` of
    `states`, over them: an image several states share held over the most calls of them).
    """
    most = {}
    for s, n in zip(states, scope.calls or [None] * len(states)):
        most[s.memory] = n if n is None else max(n, most.get(s.memory, 0))
    images = sorted(most)
    return images, scope.over(most[m] for m in images)


def play_synthetic(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    states, play, facts, keep=None, synthetic=True, volatile=VOLATILE, ran=()
):
    """The synthetic facts (:func:`awhbitahl.synth.synth`) of `play`'s frontier over the song
    set `states` with their certified `facts`, as a function of the song set's table layout
    (a :class:`darc_cyty.extents.Layout`, or None): its objects, dispatch tables and tables
    bound the synthesized states (:func:`darc_cyty.cells.synth_bounds`). `keep` (a dict)
    gets the `layout`, the `bounds` and the result as `synth`: None where not `synthetic`.
    `ran` (images and their :func:`underlay.runs`) leaves out what may use the RAM below a
    device.
    """

    def run(layout):
        bounds = {} if layout is None else cells.synth_bounds(layout)
        got = None
        if synthetic:
            got = synth.synth(states, play, volatile, facts, quiet=True, **bounds)
            if left := ran and underlay.unplaced(*ran, got.facts):
                got = got._replace(facts=underlay.without(got.facts, left))
        if keep is not None:
            keep.update(layout=layout, bounds=bounds, synth=got)
        return got

    return run


#: ``--tables``' value for no table detection (darc-cyty's ``extents.NONE``).
NO_TABLES = "none"


def tables_arg(value):
    """``--tables`` `value` as `transliterate`'s `tables`: ``detected`` (or None) the tables
    darc-cyty detects, ``none`` no table detection, else the path of a declared layout's
    JSON (darc-cyty docs/extents.md, *Declared tables*; ``tools/tabletruth.py
    export``)."""
    if value in (None, "detected"):
        return None
    if value == NO_TABLES:
        return NO_TABLES
    return json.loads(pathlib.Path(value).read_text(encoding="utf-8"))


def instructions(record, state, play):
    """The instructions the calls of `play` from one start state ran, ``{pc << 8 | opcode}``:
    `record` its certificate, `state` its image."""
    own = record["own"]
    ran = {play}.union(*own["edges"])
    return {pc << 8 | op for pc in ran for op in own["fetches"].get(pc, (state[pc],))}


def players(ran):
    """The songs of each player, ascending lists of the indices of `ran` (each song's
    `instructions`), by their first: two songs are of one player where most of the
    instructions the shorter of them runs are the other's too, and so are the songs such
    pairs join."""
    size = [len({k >> 8 for k in own}) for own in ran]
    out = []
    for i, own in enumerate(ran):
        near, far = [i], []
        for songs in out:
            if any(
                2 * len({k >> 8 for k in own & ran[j]}) > min(size[i], size[j])
                for j in songs
            ):
                near += songs
            else:
                far.append(songs)
        out = [*far, near]
    return sorted(map(sorted, out))


def player_dir(root, songs, every):
    """The directory in `root` of the lift of the player of `songs`: `root` itself for the
    first of `every` (``info["players"]``, None one player), else its first song's."""
    return pathlib.Path(
        root, *([] if not every or songs == every[0] else [f"song{songs[0]}"])
    )


@dataclass(frozen=True)
class Player:
    """What one lift is made from: the `states` play at `play` is called from, a song each,
    `held` their scope and `facts` their certified facts; `end` that of the loaded images, `got`
    the songs' :mod:`interrupt_play` players where the tune's interrupts call it, `moved` the
    :class:`underlay.Underlay` of its states."""

    play: int
    states: list
    held: runscope.Held
    facts: object
    end: int
    got: dict = None
    moved: underlay.Underlay = None

    def part(self, at):
        """The player of the songs at the indices `at`, its facts those of their runs alone."""
        if len(at) == len(self.states):
            return self
        states = [self.states[i] for i in at]
        held = self.held.over(self.held.calls[i] for i in at)
        facts = play_facts(states, self.play, held)
        return replace(self, states=states, held=held, facts=facts)

    def songs(self):
        """The labels of its songs."""
        return [s.label for s in self.states]


def transliterate(psid, header, **options):
    """(c, h, info) of one player of `psid`: the first of its `lifts`, whose `options` it
    takes, by default the start song's."""
    return next(lifts(psid, header, **options))


def lifts(  # pylint: disable=too-many-arguments,too-many-locals
    psid,
    header,
    lines=False,
    split=False,
    tables=None,
    *,
    compact=False,
    variants=(),
    synthetic=True,
    info_path=None,
    keep=None,
    scope=None,
    song=None,
):
    """(c, h, info) of each player of `psid` (`players`), the one of `song` (default the start
    song) first: lifted once from the start state of every song it plays (`song_states`) on
    the boot RAM, with play's certified run facts from them (`play_facts`); the C includes
    `header`, `h` the start song's or, of another player, its first song's (each of its songs'
    in ``info["headers"]`` by its 0-based number); ``info["players"]``, where there are
    several, the songs of each as they are lifted; `lines`: with deity-informant's `#line`
    markers (docs/sizes.md, *Byte ownership*); `compact` retains byte operations for C64
    builds; `split`: `c` the translation units `{file: text}` with the host's
    (:func:`host_unit`), else one text; `tables` the proof's table layout (`tables_arg`:
    None detected, ``none`` or a declared layout); `variants` PSIDs of the same player with
    other song data, their songs' start states in the song set too, each song's header by
    ``(i, song)`` for the `i`-th variant; `synthetic` joins play's synthetic facts
    (`play_synthetic`) for the code's paths, folding the sides they find unreachable
    (`False`: the song set's facts alone); `info_path`: where the lift writes its info as
    JSON, its construct records beside it (deity-informant docs/folds.md), that name in its
    `player_dir` for another player; `keep` (a dict) gets the products of the last lift's
    stages: `states`, `facts`, and `play_synthetic`'s; `scope` (a :class:`runscope.Asked`,
    None the default) the calls the facts hold over, the scope held in ``info["scope"]``.
    """
    head = parse_sid_header(psid)
    start = default_song(psid)
    load, _, play, image = psid_parts(psid)
    options = {"lines": lines, "split": split, "tables": tables, "compact": compact}
    options.update(variants=variants, synthetic=synthetic, keep=keep)
    if not played(psid):
        if head.is_basic or variants or tables is not None or lines:
            raise ValueError(
                "machine-code SID required without variants, tables or line directives"
            )
        options["synthetic"] = False
        got, states, held, facts = called(psid, scope)
        made = [None]
        if facts is not None:
            whole = Player(got[start].entry, states, held, facts, 0, got)
            made = list(_lifted(psid, header, whole, song, info_path, options))
        if None in made:
            made = [
                interrupt_lift.translate(
                    psid, header, split, scope, keep, info_path=info_path
                )
            ]
        yield from made
        return
    states = song_states(psid)
    states.sort(key=lambda s: s.label != start)
    end = load + len(image)
    for i, v in enumerate(variants):
        states += [replace(s, label=(i, s.label)) for s in song_states(v)]
        end = max(end, load + len(psid_parts(v)[3]))
    held = play_scope(states, psid, variants, scope)
    states, facts, moved = separated(states, psid, play, held, end)
    whole = Player(play, states, held, facts, end, moved=moved)
    yield from _lifted(psid, header, whole, song, info_path, options)


def _lifted(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    psid, header, whole, song, info_path, options
):
    """The :func:`_lift` of each player among the songs of `whole`, that of `song` first."""
    own = [range(len(whole.states))]
    if len(whole.states) > 1:
        records = zip(whole.facts.certificates, whole.states)
        own = players([instructions(r, s.memory, whole.play) for r, s in records])
    labels = whole.songs()
    own.sort(key=lambda at: song not in [labels[i] for i in at])
    songs = [[labels[i] for i in at] for at in own]
    for at, mine in zip(own, songs):
        path = {}
        if info_path is not None:
            info_path = pathlib.Path(info_path)
            folder = player_dir(info_path.parent, mine, songs)
            folder.mkdir(parents=True, exist_ok=True)
            path["info_path"] = folder / info_path.name
        made = _lift(psid, header, whole.part(at), path, **options)
        if made and len(songs) > 1:
            made[2]["players"] = songs
        yield made
        if made is None:
            return


def _lift(  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    psid,
    header,
    one,
    path,
    *,
    lines,
    split,
    tables,
    compact,
    variants,
    synthetic,
    keep,
):
    """(c, h, info) of the :class:`Player` `one`, `path` the keywords of where the lift writes
    its info and the others as `lifts` takes them; None where the tune's interrupts call it
    and its lift is no translation of what they run."""
    play, states, facts = one.play, one.states, one.facts
    if one.got:
        ram, loaded = states[0].memory, interrupt_play.program(facts, states)
    else:
        ram, loaded = boot_ram(psid), (psid_parts(psid)[0], one.end)
        play, states, facts = driven(states, psid, variants, one.held, facts)
        states, facts = rom_view(states, play, one.held, facts)
    volatile = device_spans(states, play, one.held)
    ran = ()
    if synthetic and (one.moved or one.held.calls is not None):
        images, held = distinct(states, one.held)
        ran = images, _runs(images, held, play)
    if keep is None:
        paths = (
            play_synthetic(states, play, facts, volatile=volatile, ran=ran)
            if synthetic
            else None
        )
    else:
        keep.update(states=states, facts=facts, scope=one.held)
        paths = play_synthetic(states, play, facts, keep, synthetic, volatile, ran)
    c, h, info = cgen.translate(
        ram,
        [(play, ENTRIES[1])],
        volatile,
        SENSITIVE,
        loaded=loaded,
        header=header,
        states=states,
        prologue=ENTRIES[0],
        devices=MODEL,
        lines=lines,
        split=split,
        compact=compact,
        proof=facts,
        synthetic=paths,
        **({} if tables is None else {"tables": tables}),
        **path,
    )
    if one.got and info["unbounded"]:
        print(
            "interrupt player refused: its lift has unbounded accesses", file=sys.stderr
        )
        return None
    if one.got and not interrupt_play.same(
        psid,
        {k: one.got[k] for k in one.songs()},
        one.held,
        overrun_remap(info["overruns"]),
    ):
        print("interrupt player refused: its overrun rule changes it", file=sys.stderr)
        return None
    info["scope"], info["entry"] = one.held.json(), play
    if one.moved:
        info["underlay"] = one.moved.json()
        if any(site["pc"] in one.moved.insns for site in info["overruns"]):
            raise runfacts.Unproven("play overruns a table in the RAM below a device")
    status = ENTRIES[1] in info.get("status", ())
    if status:
        play_header(info, psid, variants)
        h = info["headers"][states[0].label]
    if split:
        return {**c, f"{stem(header)}_host.c": host_unit(header, status)}, h, info
    return c + HOST_REPLAYED, h, info


def song_build(root, psid, song):
    """The build directory of 0-based `song` of `psid` in a tune's build directory `root`:
    `root` itself for the PSID's start song, else root/song<song>."""
    root = pathlib.Path(root)
    return root if song == default_song(psid) else root / f"song{song}"


def stem(header):
    """The name the units of a translation including `header` share."""
    return pathlib.PurePath(header).stem


def host_unit(header, status=False):
    """levytayshun's C64 host replaying init (`tune_init` ignores its song: each song builds
    with its own header) as a translation unit: the entries' prototypes before it."""
    protos = PROTOS.format(status=", uint8_t p" if status else "")
    return f'#include "{header}"\n{protos}{HOST_REPLAYED}'


def write(out_dir, c, h, header, *, annotate=True):
    """The C paths of translation `c` (units `{file: text}`, or one text as <stem>.c) written
    into out_dir with its `header` text `h`."""
    out = pathlib.Path(out_dir)
    (out / header).write_text(h, encoding="utf-8")
    units = {f"{stem(header)}.c": c} if isinstance(c, str) else c
    for name, text in units.items():
        (out / name).write_text(text, encoding="utf-8")
    play = out / f"{stem(header)}_play.c"
    if annotate and play.name in units:
        state = out / f"{stem(header)}_state.c"
        reading.emit(play, state if state.name in units else None)
    return [out / name for name in units]


def trap_source(out_dir):
    """levytayshun's C64 `trap`, written as out_dir/cgen_trap.c: its own translation unit."""
    path = pathlib.Path(out_dir) / "cgen_trap.c"
    path.write_text(TRAP, encoding="utf-8")
    return path


#: A ``static const`` table deity-informant names by the address of its first byte, and its data.
TABLE = re.compile(r"\btable_[0-9a-f]{4}(?:_[0-9a-f]{4})?\b(\[\] = \{[^}]*\})?")


def code(c):
    """The code of generated C `c` (a text, or units by name): its constant tables renamed in
    order of first use and their data elided, what a lift of the same program from data at
    other addresses keeps (the tables' names carry their addresses, their data the data's
    pointers)."""
    text = "".join(c[k] for k in sorted(c)) if isinstance(c, dict) else c
    names = {}

    def sub(m):
        name = m[0][: len(m[0]) - len(m[1] or "")]
        return names.setdefault(name, f"table{len(names)}") + (
            "[] = {}" if m[1] else ""
        )

    return TABLE.sub(sub, text)


def compiler_inputs(psid, header, song, variants):
    """Compact split units and the selected header, scoped to one installed lifter."""
    directory = os.getenv("GI_LIFT_CACHE")
    if directory:
        variants = tuple(variants)
        sources = [hashlib.sha256(data).hexdigest() for data in (psid, *variants)]
        key = hashlib.sha256(json.dumps([sources, header, song]).encode())
        path = pathlib.Path(directory) / f"{key.hexdigest()}.json"
        if path.is_file():
            c, h = json.loads(path.read_bytes())
            if any(pathlib.Path(name).name != name for name in c):
                raise ValueError("invalid cached translation unit")
            return c, h
    c, h, info = transliterate(
        psid, header, compact=True, split=True, variants=variants, song=song
    )
    if song is not None:
        h = info["headers"][song]
    if directory:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as tmp:
            staged = pathlib.Path(tmp) / path.name
            staged.write_text(json.dumps([c, h]), encoding="utf-8")
            staged.replace(path)
    return c, h


def build(  # pylint: disable=too-many-arguments
    psid, out_dir, name="gen", flags=(), song=None, *, variants=()
):
    """(PRG path, units, h) of the C generated from `psid` as translation units of out_dir/name.h,
    `song`'s header (default the start song's; ``(i, song)`` a song of the `i`-th of
    `variants`, as `transliterate` takes them), built for the C64 by `compile_prg`.
    """
    if not played(psid):
        raise ValueError("use the native interrupt translation for a SID without play")
    c, h = compiler_inputs(psid, f"{name}.h", song, variants)
    paths = write(out_dir, c, h, f"{name}.h", annotate=False)
    return compile_prg(paths, name, flags), c, h


#: $CC flags of a unit's bitcode left for the whole program's optimization (`-Os` kept).
UNIT = ("-flto", "-Xclang", "-disable-llvm-passes", "-c")
#: $CC flags linking units' bitcode into one module, unoptimized.
MERGE = ("-flto", "-r", "-nostdlib", "-Wl,--lto-O0,--lto-emit-llvm")


def compile_prg(units, name="gen", flags=()):
    """name.prg beside `units` (C paths) built by $CC (default mos-c64-clang) with cgen_trap.c
    and c64/driver.c from the units' bitcode linked into one module (name.bc), optimized as one
    file is; symbols in PRG.elf."""
    out = pathlib.Path(units[0]).parent
    prg, module = out / f"{name}.prg", out / f"{name}.bc"
    cc = [
        os.environ.get("CC", "mos-c64-clang"),
        "-Os",
        *flags,
        f"-I{out}",
        f"-I{DRIVER}",
    ]
    bcs = [f"{u}.bc" for u in units]
    for unit, bc in zip(units, bcs):
        subprocess.run([*cc, *UNIT, "-o", bc, unit], check=True)
    subprocess.run([cc[0], *MERGE, "-o", module, *bcs], check=True)
    subprocess.run(
        [*cc, "-o", prg, module, trap_source(out), DRIVER / "driver.c"], check=True
    )
    return prg


def song_builds(root, psid, made, header, *, annotate=True):
    """Each song but the start song of `psid` written into its `song_build` of `root` as gen/:
    the units of its player's lift among `made` (`lifts`) with its own header from
    ``info["headers"]``, and of another player than the start song's its overruns.json and
    song_data.json (`reports`); `root`/songs lists those songs, one per line, and
    `root`/players those of another player. The songs' units paths."""
    out, listed = [], {"songs": [], "players": []}
    for i, (c, _, info) in enumerate(made):
        for k in info["headers"]:
            if k == default_song(psid):
                continue
            gen = song_build(root, psid, k) / "gen"
            gen.mkdir(parents=True, exist_ok=True)
            paths = write(gen, c, info["headers"][k], header, annotate=annotate)
            units = "".join(f"{p}\n" for p in paths)
            (gen / "units").write_text(units, encoding="utf-8")
            out.append(paths)
            listed["songs"].append(k)
            if i:
                reports(info, gen / "overruns.json", gen / "song_data.json")
                listed["players"].append(k)
    for name, songs in listed.items():
        text = "".join(f"{k}\n" for k in songs)
        pathlib.Path(root, name).write_text(text, encoding="utf-8")
    return out


def reports(info, overruns=None, song_data=None):
    """Write a lift's ``info["overruns"]`` and ``info["song_data"]`` (null where the lifter has
    none) as JSON to the paths given."""
    if overruns:
        text = json.dumps(info["overruns"])
        pathlib.Path(overruns).write_text(text, encoding="utf-8")
    if song_data:
        text = json.dumps(info.get("song_data"))
        pathlib.Path(song_data).write_text(text, encoding="utf-8")


def main(argv=None):
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("psid")
    ap.add_argument(
        "--verify-interrupts",
        action="store_true",
        help="compile timed C and compare each song on the native C64",
    )
    ap.add_argument(
        "out", help="the start song's output directory (cgen_trap.c in it too)"
    )
    ap.add_argument("--header", required=True, help="the units' header name")
    ap.add_argument("--list", help="write the units' paths, one per line, to this file")
    ap.add_argument("--overruns", help="write info['overruns'] as JSON to this file")
    ap.add_argument(
        "--song-data",
        help="write info['song_data'] (null where the lifter has none) here",
    )
    ap.add_argument(
        "--tables",
        type=tables_arg,
        help="the table layout: detected (default), none, or a declared layout's JSON path",
    )
    ap.add_argument(
        "--song-builds",
        help="the tune's build directory: each other song's units and header in its "
        "song_build/gen, those songs listed in its `songs`",
    )
    ap.add_argument(
        "--no-reading",
        action="store_true",
        help="omit annotated copies for compiler-only builds",
    )
    runscope.arguments(ap)
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    psid = pathlib.Path(args.psid).read_bytes()
    scope = runscope.asked(args)
    if not played(psid) and not scope.hvsc:
        root = next(
            (
                p
                for p in pathlib.Path(args.psid).resolve().parents
                if (p / runscope.LISTED).is_file()
            ),
            None,
        )
        scope = replace(scope, hvsc=root)
    made = list(
        lifts(
            psid,
            args.header,
            compact=True,
            split=True,
            tables=args.tables,
            scope=scope,
        )
    )
    c, h, info = made[0]
    paths = write(out, c, h, args.header, annotate=not args.no_reading)
    if "cycles" in info:
        (out / "interrupts.json").write_text(
            json.dumps({"cycles": info["cycles"], "scope": info["scope"]}),
            encoding="utf8",
        )
        if args.verify_interrupts:
            counts = interrupt_lift.verify(psid, paths, info, out / "interrupts.so")
            for song, n in counts.items():
                print(f"song {song}: {n} timed SID writes matched")
    elif args.verify_interrupts:
        ap.error("--verify-interrupts needs an interrupt-driven SID")
    else:
        trap_source(out)
    if args.song_builds:
        song_builds(
            args.song_builds, psid, made, args.header, annotate=not args.no_reading
        )
    if args.list:
        pathlib.Path(args.list).write_text(
            "".join(f"{p}\n" for p in paths), encoding="utf-8"
        )
    reports(info, args.overruns, args.song_data)
    for c, _, info in made:
        times = " ".join(f"{k} {v:.2f}s" for k, v in info["times"].items())
        size = sum(len(t) for t in c.values())
        print(
            f"{out}: {len(c)} units, {size} B, {len(info['traps'])} traps, "
            f"{len(info['headers'])} songs; scope {runscope.spell(info['scope'])}; {times}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
