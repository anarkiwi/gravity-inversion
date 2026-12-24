"""Run an interrupt-path translation on jennings-handler's timed C64."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

from jennings_handler import interrupt, sid_image

from recovery.c64run import failure
from recovery.objects import C64, object_bytes

TUNECACHE = C64.parent / "fixtures" / "tunecache"


def build(source, directory):
    """Compile one translation unit to a host library and size its C64 object."""
    library = Path(directory) / "lift.so"
    command = ["cc", "-std=c11", "-O2", "-fPIC", "-shared", "-I", source.parent]
    done = subprocess.run(
        [*command, source, "-o", library], capture_output=True, text=True, check=False
    )
    if done.returncode:
        return failure("compile", done.stderr)
    try:
        return {"library": library, "bytes": len(object_bytes(source, True))}
    except subprocess.CalledProcessError as error:
        return failure("compile", error.stderr.decode(errors="replace"))


def run(library, sid, cycles):
    """SID writes each song's translation makes in step with the original CPU."""
    os.environ.setdefault("PYSID_TUNECACHE", str(TUNECACHE))
    image = sid_image(Path(sid).read_bytes())
    try:
        writes = [
            interrupt.verify_translation(image, int(song), count, library)
            for song, count in sorted(cycles.items())
        ]
    except (ValueError, RuntimeError) as error:
        return failure("run", f"error: {error}")
    return {
        "writes": writes,
        "calls": len(writes),
        "cycles": sum(cycles.values()),
        "peak": max(cycles.values()),
        "events": sum(writes),
        "digest": hashlib.sha256(repr(writes).encode()).hexdigest(),
    }


def scope(source):
    """The cycles the lift recorded for each song."""
    info = json.loads(source.with_name("info.json").read_bytes())
    return {song: int(count) for song, count in info["cycles"].items()}


def measure(source, directory, sid, cycles):
    """Build and run one arm: its size and verified writes, or its failure."""
    made = build(source, directory)
    if "library" not in made:
        return made
    ran = run(made["library"], sid, cycles)
    return ran if "stage" in ran else {**ran, "bytes": made["bytes"]}
