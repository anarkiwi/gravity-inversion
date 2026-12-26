"""What generated C says, read from its syntax tree and the lift's ``info``."""

from functools import lru_cache
import json
import string
from typing import NamedTuple

from tree_sitter import Language, Parser, Query, QueryCursor
import tree_sitter_c

C = Language(tree_sitter_c.language())
PARSER = Parser(C)
NAMES = Query(
    C,
    "[(identifier) (type_identifier) (field_identifier) (statement_identifier)"
    " (primitive_type)] @name (preproc_arg) @body",
)


class Token(NamedTuple):
    """A name in C text and where it starts, in bytes."""

    start: int
    name: str


@lru_cache(maxsize=64)
def tokens(code):
    """The names in C text or bytes in order, those in macro bodies too; not those in
    comments and strings."""
    data = code.encode() if isinstance(code, str) else code
    found = QueryCursor(NAMES).captures(PARSER.parse(data).root_node)
    out = [Token(n.start_byte, n.text.decode()) for n in found.get("name", ())]
    for body in found.get("body", ()):
        out += (Token(body.start_byte + t.start, t.name) for t in tokens(body.text))
    return tuple(sorted(out))


def names(*codes):
    """The names C texts mention."""
    return {t.name for code in codes for t in tokens(code)}


def rename(code, new):
    """C text or bytes with each name ``new`` maps replaced."""
    data = code.encode() if isinstance(code, str) else code
    out, last = [], 0
    for start, name in tokens(code):
        if name in new:
            out += data[last:start], new[name].encode()
            last = start + len(name.encode())
    data = b"".join(out) + data[last:]
    return data.decode() if isinstance(code, str) else data


def numbered(name, *stems):
    """Whether ``name`` is one of ``stems`` and a decimal number (``v12``)."""
    stem = name.rstrip(string.digits)
    return stem != name and stem in stems


HEX = frozenset(string.digits + "abcdefABCDEF")


def addressed(name, *stems):
    """Whether ``name`` is one of ``stems``, a number if any, ``_`` and hex digits (``O2_1``)."""
    stem, _, digits = name.partition("_")
    return (
        stem.rstrip(string.digits) in stems and bool(digits) and HEX.issuperset(digits)
    )


def state_array(name, arrays=None):
    """Whether ``name`` is a state array: one of ``info["arrays"]``, or by its old spelling
    where the lifter gives none."""
    return numbered(name, "array") if arrays is None else name in arrays


def lifted_arrays(path):
    """``info["arrays"]`` of the info.json beside the lift at ``path``, None without."""
    try:
        info = json.loads(path.with_name("info.json").read_bytes())
    except FileNotFoundError:
        return None
    return info.get("arrays")
