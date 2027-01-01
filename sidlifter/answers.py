"""One device under two players: the answers a player and its translation read alike.

A read of a device answers by the time it is made at, which a translation does not keep. For
a comparison both sides read through :class:`Answers`: a byte the C64's device model
(:data:`c64host.devices.MODEL`) lets the register hold after the writes made to it, drawn
by the seed, the call, the register and the SID accesses the call made before it. The reads of
:data:`ORDERED` are accesses too, compared in order with the writes: players alike up to a read
of one get the same answer there.
"""

import zlib

from deity_informant.devices import State
from vagrant_moses import memmap as mm

from sidlifter.c64host.devices import MODEL


def io_mapped(ddr, port):
    """Whether the 6510 port's direction and data bytes map I/O at ``$D000``."""
    return mm.banking((port | ~ddr) & (mm.LORAM | mm.HIRAM | mm.CHAREN))[-1]


#: What marks a read among a call's accesses.
READ = "read"
#: The registers whose reads :meth:`Answers.accesses` gives: voice 3's oscillator and envelope.
ORDERED = (0xD41B, 0xD41C)


class Answers:
    """An ``observe`` hook of ``sidtrace``'s traces: every device read of a play call answers
    by ``seed``, and :meth:`accesses` gives the reads of :data:`ORDERED` and the SID writes the
    bus sees, with the byte a read-modify-write writes back before its result and without those
    the port gives to the RAM below the SID, which a write to a device leaves as it is. The
    reads the instructions ``dropped`` make are answered and not given."""

    def __init__(self, seed=0, dropped=()):
        self.seed, self.dropped = seed, frozenset(dropped)
        #: The registers read, by canonical address.
        self.read = set()
        self._calls = {}

    def __call__(self, mpu, _, log):
        mem, state, last = mpu.memory, State(MODEL), [()]
        spans = [a for lo, hi in mm.VOLATILE for a in range(lo, hi)]
        ram = bytearray(memoryview(mem))

        def read(addr):
            if not io_mapped(mem[0], mem[1]):
                return ram[addr]
            if len(log.calls) < 2:
                return None
            reg, call = MODEL.canon(addr), len(log.calls) - 1
            self.read.add(reg)
            may = sorted(state.read(addr) or range(0x100))
            at = self.seed, call, reg, len(self._calls.get(call, ()))
            value = may[zlib.crc32(repr(at).encode()) % len(may)]
            last[0] = mpu.pc, addr, value
            if reg in ORDERED and mpu.pc not in self.dropped:
                self._calls.setdefault(call, []).append((READ, reg, value))
            return value

        def write(addr, value):
            if not io_mapped(mem[0], mem[1]):
                ram[addr] = value
                return
            state.write(addr, value, None)
            if log.calls and addr in log.registers:
                seen = self._calls.setdefault(len(log.calls) - 1, [])
                if last[0][:2] == (mpu.pc, addr):
                    seen.append((log.registers[addr], last[0][2]))
                seen.append((log.registers[addr], value))
            last[0] = ()

        mem.subscribe_to_write(spans, write)
        mem.subscribe_to_read(spans, read)

    def accesses(self, calls):
        """The accesses of each of the first ``calls`` calls, in order: ``(register, value)`` of
        a write and ``(READ, address, value)`` of a read."""
        return [self._calls.get(k, []) for k in range(calls)]
