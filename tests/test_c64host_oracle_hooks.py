# pylint: disable=missing-function-docstring,missing-class-docstring
"""MachineOracle's extension hooks: a subclass's override of each public hook is the one a
run calls."""

import pytest

from sidlifter.c64host import oracle
from sidlifter.c64host.oracle import MachineOracle

pytestmark = pytest.mark.skipif(not oracle.core(), reason="needs the native machine")

#: ``LDA $2000; STA $2001; RTS`` at $1000.
PROG = bytes.fromhex("ad0020 8d0120 60")


def image():
    img = bytearray(0x10000)
    img[0x1000 : 0x1000 + len(PROG)] = PROG
    img[0x2000] = 0x5A
    return bytes(img)


class Recording(MachineOracle):
    """Overrides read, decode and after_window, recording each call."""

    def __init__(self, *args, **kwargs):
        self.reads, self.decoded, self.windows = [], [], 0
        super().__init__(*args, **kwargs)

    def read(self, bits, addr):
        self.reads.append(addr)
        return super().read(bits, addr)

    def decode(self, mc):
        self.decoded.append(mc.mpu.pc)
        super().decode(mc)

    def after_window(self):
        self.windows += 1


def test_python_backend_calls_the_overridden_read_decode_and_after_window():
    o = Recording(image())
    assert not o.native
    run = o.run([(0x1000, 0)])
    assert run.returned
    assert {0x1000, 0x1003, 0x1006} <= set(o.decoded)
    assert {0x1000, 0x1001, 0x1002, 0x1006} <= set(o.reads)
    assert o.windows >= 1


def test_a_read_override_alone_selects_the_python_backend_and_is_called():
    seen = []

    class Patched(MachineOracle):
        def read(self, bits, addr):
            v, where = super().read(bits, addr)
            seen.append((addr, v))
            return v, where

    o = Patched(image())
    assert not o.native
    o.run([(0x1000, 0)])
    assert (0x1000, 0xAD) in seen and (0x1003, 0x8D) in seen


@pytest.mark.skipif(not oracle.SMC_NATIVE, reason="needs the native SMC recorder")
def test_native_backend_returns_the_overridden_native_run():
    marker = object()

    class Native(MachineOracle):
        windows = 0

        def native_run(self):
            base = super().native_run()
            assert base.returned
            return marker

        def after_window(self):
            type(self).windows += 1

    o = Native(image(), backend="native")
    assert o.native
    assert o.run([(0x1000, 0)]) is marker
    assert Native.windows >= 1
