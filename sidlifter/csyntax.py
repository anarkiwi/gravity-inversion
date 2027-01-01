"""What generated C says, read from its syntax tree and the lift's ``info``."""

from functools import lru_cache
from itertools import accumulate
import string
from typing import NamedTuple

from tree_sitter import Language, Parser, Query, QueryCursor
import tree_sitter_c

from deity_informant.words import words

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
ARRAYS = Query(
    C,
    "(init_declarator declarator: (array_declarator declarator: (identifier) @name)"
    " value: (initializer_list) @body)",
)
INCLUDES = Query(C, "(preproc_include path: (string_literal) @path)")
STRUCTS = Query(C, "(struct_specifier name: (_) @name body: (_) @body)")
_BYTE_LOCALS = Query(
    C,
    """(compound_statement
         (declaration . type: (_) @type
            declarator: [(identifier) @name
                         (init_declarator declarator: (identifier) @name)])
         (#eq? @type "uint8_t"))""",
)
HEX = frozenset(string.hexdigits)


def slug(label):
    """``label`` with each run of characters a C name cannot hold as one underscore."""
    parts = words(label)
    return "".join(p if p[0].isalnum() or p[0] == "_" else "_" for p in parts)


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


def integers(*codes):
    """The value of each macro defined as an integer literal."""
    values = {name: integer(body) for name, body in defines(*codes).items()}
    return {name: value for name, value in values.items() if value is not None}


def literals(body):
    """The values of a list of integer literals, braced or not, None of other text."""
    items = body.translate(str.maketrans("{},", "   ")).split()
    values = list(map(integer, items))
    return None if None in values else values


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


@lru_cache(maxsize=64)
def variables(code):
    """``{name: extent, None of a scalar}`` of the bytes C text defines at file scope, not
    those of a storage class."""
    found = {}
    for node in PARSER.parse(_data(code)).root_node.named_children:
        if node.type != "declaration" or text(node.children[0]) != "uint8_t":
            continue
        for place in node.children_by_field_name("declarator"):
            if place.type == "init_declarator":
                place = field(place, "declarator")
            if place.type == "array_declarator":
                size = integer(text(field(place, "size")))
                found[text(field(place, "declarator"))] = size
            elif place.type == "identifier":
                found[text(place)] = None
    return found


def undefined(code, wanted):
    """C text with the data of the constant arrays whose names are ``wanted`` elided."""
    data, out, last = _data(code), [], 0
    for _, node in QueryCursor(ARRAYS).matches(PARSER.parse(data).root_node):
        body = node["body"][0]
        if wanted(text(node["name"][0])):
            out += data[last : body.start_byte], b"{}"
            last = body.end_byte
    return (b"".join(out) + data[last:]).decode()


@lru_cache(maxsize=64)
def structs(code):
    """``{name: [member]}`` of the structures C text defines, their members in order."""
    found = {}
    for _, node in QueryCursor(STRUCTS).matches(PARSER.parse(_data(code)).root_node):
        members = node["body"][0].named_children
        found[text(node["name"][0])] = [
            text(name)
            for member in members
            for name in member.children_by_field_name("declarator")
        ]
    return found


def includes(code):
    """The paths of the files C text includes in quotes, in order."""
    found = QueryCursor(INCLUDES).captures(PARSER.parse(_data(code)).root_node)
    paths = sorted(found.get("path", ()), key=lambda node: node.start_byte)
    return [text(node).strip('"') for node in paths]


def line_starts(code):
    """The offset each line of a text starts at."""
    lengths = (len(line) + 1 for line in code.split("\n"))
    return list(accumulate(lengths, initial=0))[:-1]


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


def address_table(name):
    """Whether ``name`` is a constant table by the address of its first byte, and another
    where the lifter splits it (``table_1f0c``, ``table_1f0c_2000``)."""
    kind, *places = name.split("_")
    return (
        kind == "table"
        and len(places) in (1, 2)
        and all(len(p) == 4 and HEX.issuperset(p) and p == p.lower() for p in places)
    )


def state_array(name, arrays=None):
    """Whether ``name`` is a state array: one of ``arrays`` (:func:`accessors.state`), or by
    its spelling in lifts that list none."""
    return numbered(name, "array") if arrays is None else name in arrays


def _register(name):
    """``(register, address, suffix)`` of a generated ``reg_a_1234_2`` local, else None."""
    head, *parts = name.split("_")
    if head != "reg" or len(parts) not in (2, 3):
        return None
    reg, address, *serial = parts
    hexadecimal = 0 < len(address) <= 4 and HEX.issuperset(address)
    spelled = reg.isalpha() and name == name.lower() and hexadecimal
    suffix = "".join(f"_{n}" for n in serial)
    return (
        (reg, address, suffix) if spelled and (suffix or "_0")[1:].isdecimal() else None
    )


def _view_local(name, views):
    """``(next_ or empty, view, suffix)`` of a local named for one of ``views``, else None."""
    alias = name.removeprefix("next_")
    step = name.removesuffix(alias)
    stem, _, serial = alias.rpartition("_")
    if alias in views:
        return step, alias, ""
    return (step, stem, f"_{serial}") if stem in views and serial.isdecimal() else None


def _local_names(code, registers, views, external):
    """Keep register identity and the distance between producer PCs across relocation."""
    root = PARSER.parse(_data(code)).root_node
    matches = QueryCursor(_BYTE_LOCALS).captures(root).get("name", ())
    result = {}
    origin = None
    for node in sorted(matches, key=lambda n: n.start_byte):
        name = text(node)
        if name in external:
            continue
        if found := _register(name):
            reg, address, suffix = found
            if reg in registers and f"reg_{reg}_{address}" not in external:
                pc = int(address, 16)
                if origin is None:
                    origin = pc
                result[name] = f"reg_{reg}_pc{(pc - origin) & 0xffff:04x}{suffix}"
        elif found := _view_local(name, views):
            step, alias, suffix = found
            result[name] = step + views[alias] + suffix
    return result


def relocated(code, registers, layout):
    """Normalize address-based names while preserving caller-defined storage and views."""
    external = set(layout.get("storage", {}).values()) | set(layout.get("views", {}))
    code = undefined(code, lambda n: n not in external and address_table(n))
    definitions = defines(code)
    tables, views = {}, {}
    for name in dict.fromkeys(t.name for t in tokens(code)):
        if name in external:
            continue
        if address_table(name):
            tables[name] = f"table{len(tables)}"
        elif name in definitions and not _register(name):
            prefix, _, suffix = name.rpartition("_")
            if (
                prefix
                and len(suffix) == 4
                and HEX.issuperset(suffix)
                and "mlir_state" in names(definitions[name])
            ):
                views[name] = f"{prefix}_view{len(views)}"
    local = _local_names(code, registers, views, external | definitions.keys())
    return rename(code, tables | views | local)
