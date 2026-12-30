"""Apply tracker names to proven storage spans without moving mapped source lines."""

import re

from tree_sitter import Query, QueryCursor

import archive_access
import fieldnames
import mosviews
import csyntax
import playerlayout
import wordstores
from c64host.devices import named

_READS = Query(
    csyntax.C,
    """
(call_expression function: (identifier) @fn
 arguments: (argument_list
   (subscript_expression argument: [
      (identifier) @lo
      (field_expression argument: (identifier) @lo_owner field: (field_identifier) @lo)
   ] index: (_) @i)
   (subscript_expression argument: [
      (identifier) @hi
      (field_expression argument: (identifier) @hi_owner field: (field_identifier) @hi)
   ] index: (_) @j))) @join
(subscript_expression argument: (identifier) @array index: (_) @index) @element
""",
)
_RESERVED = set(
    "auto break case char const continue default do double else enum extern "
    "float for goto if int long register return short signed sizeof static struct switch typedef "
    "union unsigned void volatile while true false bool NULL".split()
)


def _names(tables, info, taken):
    """Match contiguous slices in element order, preferring a table's own base."""
    names, used = {}, set()
    for key, (lo, hi) in info["memory"].items():
        if key in info.get("windows", {}) or key in info.get("indices", {}):
            continue
        step = info.get("strides", {}).get(key, 1)
        candidates = [
            t
            for t in tables
            if lo in t.places and hi in t.places and (lo == hi or step == t.stride)
        ]
        if not candidates:
            continue
        table = min(candidates, key=lambda t, start=lo: (start != t.address, t.length))
        name = table.spelled(table.places.index(lo))
        if not re.fullmatch("[A-Za-z][A-Za-z0-9_]*", name) or name in taken:
            continue
        names[key] = name
        used.add(table.name)
        taken.add(name)
        for action in ("read", "store"):
            helper = f"{action}_{key}_at"
            new = f"{action}_{name}_at"
            if helper in taken and new not in taken:
                names[helper] = new
                taken.add(new)
    info["layout"] = [
        {"name": t.name, "address": t.address, "used": t.name in used} for t in tables
    ]
    return names


def _absolute(index, origin):
    """Recover a machine address from a casted, origin-relative unsigned index."""
    while index.type in ("parenthesized_expression", "cast_expression"):
        index = index.named_children[-1]
    if (
        index.type != "binary_expression"
        or csyntax.text(csyntax.field(index, "operator")) != "-"
    ):
        return None
    left, right = index.named_children
    while right.type in ("parenthesized_expression", "cast_expression"):
        right = right.named_children[-1]
    if csyntax.text(right) != f"{origin}u":
        return None
    return csyntax.text(left)


def _accessors(code, info, streams):
    words = {}
    members = set(info.get("state", {}).get("members", ()))
    edits, origins = [], {}
    for _, match in QueryCursor(_READS).matches(
        csyntax.PARSER.parse(code.encode()).root_node
    ):
        nodes = {k: v[0] for k, v in match.items()}
        text = {k: csyntax.text(v) for k, v in nodes.items()}
        if "join" in nodes:
            if any(
                text.get(lane + "_owner")
                != ("mlir_state" if text[lane] in members else None)
                for lane in ("lo", "hi")
            ):
                continue
            base = text["lo"].removesuffix("_lo")
            if (
                text["fn"] != "word_join"
                or text["lo"] != base + "_lo"
                or text["hi"] != base + "_hi"
                or text["i"] != text["j"]
                or nodes["i"].type not in ("identifier", "number_literal")
            ):
                continue
            words[base] = [text["lo"], text["hi"]]
            node, replacement = nodes["join"], f"word({base}, {text['i']})"
        else:
            name = text["array"]
            if name not in streams:
                continue
            origin = info["memory"][name][0]
            address = _absolute(nodes["index"], origin)
            if not address:
                continue
            origins[name] = origin
            node, replacement = nodes["element"], f"data_at({name}, {address})"
        edits.append((node.start_byte, node.end_byte, replacement.encode()))
    result = _replace(code.encode(), edits)
    macros = []
    if words:
        macros.append(archive_access.MACROS[archive_access.READ])
    if origins:
        macros.append(archive_access.MACROS[archive_access.DATA])
        macros.extend(f"#define {name}_ORG {value}u" for name, value in origins.items())
    if macros:
        info["words"] = words
        for key in info["headers"]:
            info["headers"][key] += "\n".join(macros) + "\n"
    return result


def _replace(data, edits):
    parts, last = [], 0
    for start, end, new in sorted(edits):
        if start >= last:
            parts.extend((data[last:start], new))
            last = end
    return b"".join((*parts, data[last:])).decode()


_IO = Query(
    csyntax.C,
    """(call_expression function: (identifier) @fn
arguments: (argument_list . (_) @address))""",
)
_NUMBERS = Query(csyntax.C, "(number_literal) @number")


def _registers(code, headers):
    """Spell literal bus addresses and their affine bases with canonical register names."""
    edits, definitions = [], {}
    root = csyntax.PARSER.parse(code.encode()).root_node
    for _, call in QueryCursor(_IO).matches(root):
        if csyntax.text(call["fn"][0]) not in ("io_read", "io_write"):
            continue
        arg = call["address"][0]
        for node in QueryCursor(_NUMBERS).captures(arg).get("number", ()):
            address = csyntax.integer(csyntax.text(node).rstrip("u"))
            if address is None or not 0xD000 <= address < 0xE000:
                continue
            register = named(address)
            if register is None:
                continue
            ident = register.name
            if register.index is not None:
                ident += f"_{register.index}"
            definitions[ident] = address
            edits.append((node.start_byte, node.end_byte, ident.encode()))
    if definitions:
        declarations = "".join(
            f"#define {k} 0x{v:04X}u\n" for k, v in sorted(definitions.items())
        )
        for key in headers:
            headers[key] += declarations
    return _replace(code.encode(), edits)


def apply(psid, code, info, *, header=None):
    """Rename definitions, uses, state and evidence together in shared and split builds."""
    if isinstance(code, str) and info.get("headers"):
        code = _registers(code, info["headers"])
    tables = tuple(playerlayout.layout(psid) or ())
    if "memory" not in info:
        return code
    units = {None: code} if isinstance(code, str) else code
    taken = csyntax.names(*units.values(), *info["headers"].values()) | _RESERVED
    names = _names(tables, info, taken)
    for unit in units.values():
        wordstores.inferred(unit, info, names, taken)
    for group in ("memory", "strides", "indices", "windows", "padding"):
        if group in info:
            info[group] = {names.get(k, k): v for k, v in info[group].items()}
    for group in ("vars", "fields"):
        state = info.get("state", {})
        if group in state:
            state[group] = {names.get(k, k): v for k, v in state[group].items()}
    if "members" in state:
        state["members"] = tuple(names.get(k, k) for k in state["members"])
    for collection in (units, info["headers"]):
        for key, value in collection.items():
            collection[key] = csyntax.rename(value, names)
    fieldnames.apply(units, info, tables, taken)
    if isinstance(code, str):
        streams = {t.points for t in tables if t.points}
        return wordstores.apply(_accessors(units[None], info, streams), info)
    mosviews.apply(units, info, header)
    return units
