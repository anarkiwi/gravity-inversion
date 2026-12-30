"""Project a pair of byte stores of one word onto the player's word accessor."""

from tree_sitter import Query, QueryCursor

import archive_access
import csyntax
from wordmath import bare, operation

_STORES = Query(
    csyntax.C,
    """
(compound_statement
  (expression_statement (assignment_expression
     left: (subscript_expression argument: [
       (identifier) @low
       (field_expression argument: (identifier) @low_owner field: (field_identifier) @low)
     ] index: (_) @i)
     operator: "=" right: (identifier) @value)) @first
  . (expression_statement (assignment_expression
     left: (subscript_expression argument: [
       (identifier) @high
       (field_expression argument: (identifier) @high_owner field: (field_identifier) @high)
     ] index: (_) @j)
     operator: "=" right: (_) @rhs)) @last)
""",
)


def pairs(code):
    """Adjacent low and high assignments with one stable index and one SSA source."""
    root = csyntax.PARSER.parse(code.encode()).root_node
    for _, found in QueryCursor(_STORES).matches(root):
        nodes = {n: row[0] for n, row in found.items()}
        if any(
            nodes[k].text != b"mlir_state"
            for k in ("low_owner", "high_owner")
            if k in nodes
        ):
            continue
        if nodes["i"].type not in ("identifier", "number_literal"):
            continue
        op, left, right = operation(nodes["rhs"])
        if op != ">>" or csyntax.integer(csyntax.text(bare(right))) != 8:
            continue
        if (
            csyntax.text(left) != csyntax.text(nodes["value"])
            or nodes["i"].text != nodes["j"].text
        ):
            continue
        yield nodes


def inferred(code, info, names, taken):
    """Name otherwise unnamed interleaved byte lanes proven to hold word stores."""
    for nodes in pairs(code):
        lo, hi = map(csyntax.text, (nodes["low"], nodes["high"]))
        if (
            lo in names
            or hi in names
            or lo not in info["memory"]
            or hi not in info["memory"]
        ):
            continue
        start, end = info["memory"][lo]
        if tuple(info["memory"][hi]) != (start + 1, end + 1):
            continue
        strides = info.get("strides", {})
        if strides.get(lo) != 2 or strides.get(hi) != 2:
            continue
        base = f"word_{start:04x}"
        low, high = base + "_lo", base + "_hi"
        if taken.isdisjoint((base, low, high)):
            names.update({lo: low, hi: high})
            taken.update((base, low, high))


def _initializer(first, value, index, scratch):
    """A local word read only by the two adjacent stores."""
    decl = first.prev_named_sibling
    if decl is None or decl.type != "declaration" or len(decl.named_children) != 2:
        return None
    typ, init = decl.named_children
    if typ.text != b"uint16_t" or init.type != "init_declarator":
        return None
    if csyntax.field(init, "declarator").text != value or index == value:
        return None
    names = [t.name for t in csyntax.tokens(csyntax.text(first.parent))]
    if names.count(value.decode()) != 3 or scratch in names:
        return None
    return decl, csyntax.field(init, "value").text


def _declare(info, words, members):
    info.setdefault("words", {}).update(words)
    aliases = sorted(
        members.intersection(name for pair in info["words"].values() for name in pair)
    )
    declarations = "".join(
        f"static uint8_t *const {name} = mlir_state.{name};\n" for name in aliases
    )
    if words:
        declarations += archive_access.MACROS[archive_access.WRITE] + "\n"
    for key in info["headers"]:
        info["headers"][key] += declarations


def apply(code, info):
    """Keep line numbers stable and attach both stores' origins to the call."""
    data, out, pos = code.encode(), [], 0
    mapping = info.get("source_maps", {}).get(None, {})
    words = {}
    members = set(info.get("state", {}).get("members", ()))
    for nodes in pairs(code):
        low, high = map(csyntax.text, (nodes["low"], nodes["high"]))
        base = low.removesuffix("_lo")
        if base == low or high != base + "_hi":
            continue
        if (low in members) != ("low_owner" in nodes) or (high in members) != (
            "high_owner" in nodes
        ):
            continue
        start, end = nodes["first"], nodes["last"]
        if start.start_byte < pos:
            continue
        i, j = start.start_point.row + 1, end.end_point.row + 1
        value, index = nodes["value"].text, nodes["i"].text
        init = _initializer(start, value, index, base + "_x")
        if init and init[0].start_byte >= pos:
            start, value = init
            line = start.start_point.row + 1
            if line != i and i in mapping:
                mapping[line] = (*mapping.get(line, ()), *mapping.pop(i))
            i = line
        out.extend(
            (
                data[pos : start.start_byte],
                b"word_set(" + base.encode() + b", " + index + b", " + value + b");",
                b"\n" * (j - i),
            )
        )
        if i != j and j in mapping:
            mapping[i] = (*mapping.get(i, ()), *mapping.pop(j))
        pos = end.end_byte
        words[base] = [low, high]
    if words or info.get("words"):
        _declare(info, words, members)
    return b"".join((*out, data[pos:])).decode()
