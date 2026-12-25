"""The player a tune without a play address runs from its interrupts, as a play routine:
jennings-handler's ``player.find`` for each song, one entry shared by all of them."""

import functools
import math
from dataclasses import replace

from awhbitahl.components import MAX_CYCLES
from awhbitahl.facts import footprint
from awhbitahl.provenance import State
from awhbitahl.runfacts import Unproven
from cloudchaymber import masks
from jennings.devices.mpu6502 import MPU
from jennings.memory import ObservableMemory
from jennings_handler import player, sid_image
from pypsid import parse_sid_header
from pysidtracker.emu import SidWriteLog
from pysidtracker.songlength import calls_per_second
from vagrant_moses import memmap as mm

import runscope

#: The end of the zero page and the stack.
PAGES = 0x200
#: The addresses a SID write log keeps.
SIDS = range(mm.SID_BASE, mm.SID_BASE + 0x400)


@functools.lru_cache(maxsize=64)
def found(psid, song, calls=player.CALLS):
    """The :class:`~jennings_handler.player.Player` of 0-based `song`, compared with the
    machine over `calls` calls."""
    return player.find(sid_image(psid), song + 1, calls)


def players(psid):
    """``{song: its player}`` of `psid`, the start song first; empty unless every song has one
    at the same entry."""
    head = parse_sid_header(psid)
    out = {}
    for song in sorted(range(head.songs), key=lambda k: k != head.start_song - 1):
        out[song] = found(psid, song)
        if not out[song] or len({p.entry for p in out.values()}) > 1:
            return {}
    return out


def held_sid(got):
    """The ``(address, value)`` the player `got` finds its SIDs' writable registers set to."""
    return [(a, v) for a, v in got.sid if a % player.SPAN < mm.SID_REGS]


def states(got):
    """The start state of each of the players `got`, its SID set as the machine's was."""
    return [
        State(song, p.image, tuple((addr, value, True) for addr, value in held_sid(p)))
        for song, p in got.items()
    ]


def scope(psid, got, asked):
    """The :class:`runscope.Held` of `asked` for the players `got`: a documented length, the
    default, in calls at each song's own period."""
    asked = asked or runscope.Asked()
    if asked.calls is None and asked.mode is None:
        asked = replace(asked, mode=runscope.LENGTH)
    held = runscope.held(asked, [(psid, song) for song in got])
    if held.mode != runscope.LENGTH:
        return held
    clock = mm.video(parse_sid_header(psid).is_ntsc).clock_hz
    return held.over(
        math.ceil(calls / calls_per_second(psid, song + 1) * clock / p.period)
        for calls, (song, p) in zip(held.calls, got.items())
    )


def check(psid, got, held):
    """Raise :class:`~awhbitahl.runfacts.Unproven` where a player of `got` is not the machine's
    over the calls `held` gives its song."""
    for song, calls in zip(got, held.calls or ()):
        last = found(psid, song, calls)
        if not last:
            raise Unproven(f"song {song}: {last.kind} within {calls} calls")
        if last.calls < calls:
            raise Unproven(f"song {song}: {last.calls} of {calls} calls come")


def program(facts, starts):
    """``(lo, hi)`` of the code the calls of `facts` run and the data they read and never store
    from the `starts` states, the zero page and the stack aside."""
    held = masks.mask()
    for start in starts:
        loaded, stored, code = footprint(facts, start.memory)
        held |= code | loaded & ~stored
    held[:PAGES] = False
    return masks.hull(held)


def same(psid, got, held, remap):
    """Whether the players `got` still make the machine's SID writes over `held` with their
    accesses under the jennings Remap `remap`."""
    for song, calls in zip(got, held.calls or [p.calls for p in got.values()]):
        p = got[song]
        mpu = MPU(memory=ObservableMemory(subject=bytearray(p.image)))
        _, mpu.x, mpu.y, mpu.p = p.registers
        log = SidWriteLog(mpu, detail=False)
        for writes in trace(psid, calls, song)[1:]:
            log.start()
            mpu.run_to_rts(p.entry, 0, MAX_CYCLES, remap)
            if log.calls[-1] != writes:
                return False
    return True


def trace(psid, calls, song):
    """The SID writes that set up `song`, then those of each of `calls` calls of its player on
    the machine, each a list of ``(register, value)`` as `trace_psid`'s."""
    got = found(psid, song, calls)
    if len(got.writes) < calls:
        raise ValueError(f"song {song}: {got.kind} after {got.calls} of {calls} calls")
    return [
        [(addr % player.SPAN, value) for addr, value in writes if addr in SIDS]
        for writes in (held_sid(got), *got.writes)
    ]
