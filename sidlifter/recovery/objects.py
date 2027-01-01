"""Compile a generated source pair without linking or executing it."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from sidlifter import mos
from sidlifter.mos import C64


def object_bytes(path: Path, target: bool) -> bytes:
    """Use stdin so paired builds have the same translation unit name."""
    compiler = mos.command("-fno-lto") if target else ["gcc", "-O2", "-DCGEN_HOST"]
    with TemporaryDirectory() as directory:
        output = Path(directory) / "lift.o"
        subprocess.run(
            [
                *compiler,
                "-I",
                path.parent,
                "-I",
                C64,
                "-x",
                "c",
                "-c",
                "-",
                "-o",
                output,
            ],
            input=path.read_bytes(),
            check=True,
        )
        return output.read_bytes()
