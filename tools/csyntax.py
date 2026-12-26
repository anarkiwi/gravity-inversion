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
MACROS = Query(C, "[(preproc_def) (preproc_function_def)] @macro")
SIZED = Query(
    C,
    "(array_declarator declarator: (identifier) @name size: (_) @size) @array"
    " (preproc_arg) @body",
)
HEX = frozenset(string.hexdigits)


class Token(NamedTuple):
    """A name in C text and where it starts, in bytes."""

    start: int
    name: str


class Macro(NamedTuple):
    """A macro's parameters, None where it takes no list, and its body on one line."""

    params: tuple | None
    body: str


def field(node, name):
    """Look up a C grammar field."""
    return node.child_by_field_name(name)


def text(node):
    """Source spelling of an optional field."""
    return node.text.decode() if node else ""


def _data(code):
    return code.encode() if isinstance(code, str) else code


@lru_cache(maxsize=64)
def tokens(code):
    """The names in C text or bytes in order, those in macro bodies too; not those in
    comments and strings."""
    found = QueryCursor(NAMES).captures(PARSER.parse(_data(code)).root_node)
    out = [Token(n.start_byte, text(n)) for n in found.get("name", ())]
    for body in found.get("body", ()):
        out += (Token(body.start_byte + t.start, t.name) for t in tokens(body.text))
    return tuple(sorted(out))


def names(*codes):
    """The names C texts mention."""
    return {t.name for code in codes for t in tokens(code)}


def rename(code, new):
    """C text or bytes with each name ``new`` maps replaced."""
    data = _data(code)
    out, last = [], 0
    for start, name in tokens(code):
        if name in new:
            out += data[last:start], new[name].encode()
            last = start + len(name.encode())
    data = b"".join(out) + data[last:]
    return data.decode() if isinstance(code, str) else data


@lru_cache(maxsize=64)
def macros(*codes):
    """``{name: Macro}`` of C texts, the last definition of a name."""
    found = {}
    for code in codes:
        nodes = QueryCursor(MACROS).captures(PARSER.parse(_data(code)).root_node)
        for node in nodes.get("macro", ()):
            params = field(node, "parameters")
            found[text(field(node, "name"))] = Macro(
                tuple(map(text, params.named_children)) if params else None,
                text(field(node, "value")).replace("\\\n", " ").strip(),
            )
    return found


def redefine(code, new):
    """C text with the parameters and body of each macro ``new`` names replaced."""
    data, out, last = code.encode(), [], 0
    nodes = QueryCursor(MACROS).captures(PARSER.parse(data).root_node)
    for node in nodes.get("macro", ()):
        name = field(node, "name")
        if text(name) in new:
            end = (field(node, "value") or name).end_byte
            out += data[last : name.end_byte], new[text(name)].encode()
            last = end
    return (b"".join(out) + data[last:]).decode()


def defines(*codes):
    """``{name: body}`` of the macros of C texts that take no arguments and have a body."""
    return {
        name: macro.body
        for name, macro in macros(*codes).items()
        if macro.params is None and macro.body
    }


def integer(token):
    """The value of an unsuffixed C integer literal, None of any other text."""
    if token[:1] in string.digits and token.isalnum():
        try:
            return int(token, 0)
        except ValueError:
            return None
    return None


def numbers(code):
    """The integer literals of C text in order."""
    todo, found = [PARSER.parse(_data(code)).root_node], []
    while todo:
        node = todo.pop()
        todo += reversed(node.children)
        if node.type == "number_literal" and (value := integer(text(node))) is not None:
            found.append(value)
    return found


@lru_cache(maxsize=256)
def expression(code):
    """The syntax tree of the expression a macro's body holds, None of other text."""
    root = PARSER.parse(f"({code});".encode()).root_node
    if root.has_error or len(root.named_children) != 1:
        return None
    statement = root.named_children[0]
    return statement.named_children[0].named_children[0]


@lru_cache(maxsize=64)
def sized(code):
    """``{name: (type, size as spelled)}`` of the arrays C text declares, in macros too."""
    found = {}
    for _, node in QueryCursor(SIZED).matches(PARSER.parse(_data(code)).root_node):
        if "body" in node:
            found |= sized(node["body"][0].text)
            continue
        top = node["array"][0].parent
        while top and not field(top, "type"):
            top = top.parent
        found[text(node["name"][0])] = text(top and field(top, "type")), text(
            node["size"][0]
        )
    return found


def blocks(header):
    """The byte arrays a generated header declares at their own ``<name>_LEN``."""
    return {
        name
        for name, (kind, size) in sized(header).items()
        if kind == "uint8_t" and size == name + "_LEN"
    }


def numbered(name, *stems):
    """Whether ``name`` is one of ``stems`` and a decimal number (``v12``)."""
    stem = name.rstrip(string.digits)
    return stem != name and stem in stems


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
