"""The compiler of the C64 builds, and their flags as c64/mos.cfg holds them for make too."""

import os
import pathlib

#: The C64 driver, its header and the builds' flags.
C64 = pathlib.Path(__file__).resolve().parent.parent / "c64"
#: The flags of every C64 build.
FLAGS = (f"--config={C64 / 'mos.cfg'}",)


def command(*args):
    """The command line of $CC (default mos-c64-clang) with the C64 builds' flags, then `args`."""
    cc = os.environ.get("CC", "mos-c64-clang")
    return [cc, *FLAGS, *args]
