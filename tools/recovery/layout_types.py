"""Infer storage types, extents and view provenance from generated C."""

from typing import NamedTuple

from csyntax import PARSER, defines as defined, expression, field, integer, text
from recovery.traversal import ungroup, walk

INTEGERS = {f"{sign}int{bits}_t" for sign in ("", "u") for bits in (8, 16, 32, 64)}


class Cast(NamedTuple):
    """The conversion a view makes: the element type and the place converted."""

    const: bool
    type: str
    place: str


class View(NamedTuple):
    """A place in an array: a constant offset, or the origin of another array in it."""

    base: str
    offset: int | None
    label: str | None
    cast: Cast | None


def storage(kind, ctype, count, writable, origin=None):
    """An extent is the number of declared or observed elements, if available."""
    return {
        "kind": kind,
        "type": ctype,
        "count": count,
        "writable": writable,
        "origin": origin,
    }


def declare(root, scalars):
    """Read global scalar and one-dimensional array declarators."""
    for node in root.named_children:
        if node.type != "declaration":
            continue
        ctype = text(field(node, "type"))
        if ctype not in INTEGERS:
            continue
        writable = not any(
            text(n) == "const"
            for n in node.named_children
            if n.type == "type_qualifier"
        )
        for decl in node.children_by_field_name("declarator"):
            target = (
                field(decl, "declarator") if decl.type == "init_declarator" else decl
            )
            if target.type == "identifier":
                yield text(target), storage("scalar", ctype, 1, writable)
            elif (
                target.type == "array_declarator"
                and field(target, "declarator").type == "identifier"
            ):
                name = text(field(target, "declarator"))
                size = text(field(target, "size"))
                count = integer(size)
                if count is None:
                    count = scalars.get(size)
                init = field(decl, "value")
                if not size and init and init.type == "initializer_list":
                    items = init.named_children
                    if any(text(n).startswith("CGEN_") for n in items):
                        continue
                    if all(item.type == "number_literal" for item in items):
                        count = len(items)
                yield name, storage(
                    "array", ctype, count, writable, scalars.get(name + "_ORG")
                )


def pointer(value):
    """Decompose an optional view cast and a constant or relative byte offset."""
    node, cast = expression(value), None
    if not node or node.type != "parenthesized_expression":
        return None
    if (inner := ungroup(node)).type == "cast_expression":
        node = field(inner, "value")
        cast = _cast(field(inner, "type"), text(node))
        if not cast or node.type != "parenthesized_expression":
            return None
    base, plus, place = _operands(ungroup(node))
    if text(plus) != "+" or base.type != "identifier":
        return None
    offset, (label, minus, origin) = integer(text(place)), _operands(ungroup(place))
    if offset is not None:
        return View(text(base), offset, None, cast)
    if text(minus) == "-" and text(origin) == text(base) + "_ORG":
        if text(label).endswith("_ORG"):
            return View(text(base), None, text(label).removesuffix("_ORG"), cast)
    return None


def _operands(node):
    """The left side, operator and right side of a binary expression, else no operator."""
    return tuple(field(node, name) for name in ("left", "operator", "right"))


def _cast(node, place):
    """The conversion to a pointer to integers a type descriptor makes."""
    kind = text(field(node, "type"))
    if kind not in INTEGERS or field(node, "declarator") is None:
        return None
    const = any(n.type == "type_qualifier" for n in node.named_children)
    return Cast(const, kind, place)


def views(defines, scalars, items):
    """Resolve chained views with origins independent of packed backing offsets."""
    seen = set()

    def bind(name):
        if name in items:
            return items[name]
        if name in seen:
            return None
        seen.add(name)
        spec = pointer(defines.get(name, ""))
        if not spec:
            return None
        base, offset, label, cast = spec
        parent = bind(base)
        if not parent and not cast:
            return None
        ctype = cast.type if cast else parent["type"]
        writable = not cast.const if cast else parent["writable"]
        meta = label or name
        origin = scalars.get(meta + "_ORG")
        info = storage("view", ctype, scalars.get(meta + "_LEN"), writable, origin)
        info["base"] = base
        if offset is not None:
            info["offset"] = offset
        elif origin is not None and base + "_ORG" in scalars:
            info["offset"] = origin - scalars[base + "_ORG"]
        items[name] = info
        return info

    for name in defines:
        bind(name)


def promoted(node, items, base):
    """Link promoted scalar lvalues to the generated address-dispatch switch."""
    place = ungroup(field(node, "condition"))
    if place.type != "cast_expression" or text(field(place, "type")) != "uint16_t":
        return
    _, minus, origin = _operands(ungroup(field(place, "value")))
    if text(minus) != "-" or text(origin) != "CODE_ORG":
        return
    for case in field(node, "body").named_children:
        offset, last = integer(text(field(case, "value"))), case.named_children[-1:]
        if offset is None or not last or last[0].type != "return_statement":
            continue
        name = text(last[0].named_children[-1]).removeprefix("&")
        if name in items:
            items[name]["origin"] = (base + offset) & 65535


def binding(node):
    """Find the identifier behind pointer, initializer and array declarators."""
    while field(node, "declarator"):
        node = field(node, "declarator")
    return text(node)


def uses(root, items, scalars):
    """Identify signed interpretations at direct reads while respecting scopes."""
    live = set()

    def scan(node, local):
        if node.type in ("compound_statement", "for_statement"):
            local = local.copy()
        elif node.type == "declaration":
            local.update(map(binding, node.children_by_field_name("declarator")))
        elif node.type == "switch_statement" and "CODE_ORG" in scalars:
            promoted(node, items, scalars["CODE_ORG"])
        elif node.type == "identifier":
            name = text(node)
            if name in local:
                return
            live.add(name)
            if name in items and signed_read(node):
                items[name]["signed"] = True
        for child in node.named_children:
            scan(child, local)

    for fn in root.named_children:
        if fn.type == "function_definition":
            params = {
                binding(n)
                for n in walk(field(fn, "declarator"))
                if n.type == "parameter_declaration"
            }
            scan(field(fn, "body"), params)
    return live


def signed_read(node):
    """Distinguish a cast of an indexed byte from a cast of its index."""
    parent = node.parent
    if parent.type == "subscript_expression" and field(parent, "argument") == node:
        parent = parent.parent
    return parent.type == "cast_expression" and text(field(parent, "type")).startswith(
        "int"
    )


def integers(*codes):
    """The value of each macro defined as an integer literal."""
    values = {name: integer(body) for name, body in defined(*codes).items()}
    return {name: value for name, value in values.items() if value is not None}


def infer(source: str, header: str) -> dict:
    """Return explicit storage and used header aliases.

    Array counts for views describe the emitted extent. Numeric aliases have
    the unsigned storage width required by their value. No absolute address
    is inferred from an offset into a potentially packed backing block.
    """
    defines = defined(header)
    scalars = integers(header)
    root = PARSER.parse(source.replace("CGEN_STORAGE", "").encode()).root_node
    storage_root = PARSER.parse(defines.get("CGEN_STORAGE", "").encode()).root_node
    items = dict(declare(storage_root, scalars))
    items.update(declare(root, scalars))
    views(defines, scalars, items)
    live = uses(root, items, scalars)
    for name in sorted(live.intersection(scalars)):
        if name.startswith("CGEN_"):
            continue
        if not name.endswith(("_ORG", "_LEN", "_INIT", "_BITS", "_OVERRUN")):
            width = next(n for n in (8, 16, 32, 64) if scalars[name] < 1 << n)
            items[name] = storage("constant", f"uint{width}_t", 1, False)
    return {k: v for k, v in items.items() if k in live}
