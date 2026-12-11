"""Helpers the corpus and validation tool tests share (not collected: no ``test_`` prefix)."""

import contextlib
import fcntl
import gc
import json
from collections import Counter


def basic_program(*lines, org=0x0801):
    """A tokenised C64 BASIC program at ``org`` from ``(number, tokenised text)`` lines."""
    out = bytearray()
    for number, text in lines:
        body = number.to_bytes(2, "little") + text + b"\0"
        out += (org + len(out) + 2 + len(body)).to_bytes(2, "little") + body
    return bytes(out + b"\0\0")


SONG_POKE = basic_program(
    (10, b"\x974096,\xc2(780)\xaa1:\x9754296,15"), (20, b"\x8920")
)


def live(names):
    """Counts of the live objects whose type is named in ``names``, after a collection."""
    gc.collect()
    return Counter(t for o in gc.get_objects() if (t := type(o).__name__) in names)


def write_rows(path, rows):
    """``rows`` written to ``path`` as JSON lines; the path as a string."""
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


@contextlib.contextmanager
def locked(tmp_path_factory):
    """An exclusive lock shared by the xdist workers, for building or pulling images."""
    with open(
        tmp_path_factory.getbasetemp().parent / "docker.lock", "w", encoding="utf-8"
    ) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
