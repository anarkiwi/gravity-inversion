"""Infer storage types, extents and view provenance from generated C."""

import re

from recovery.traversal import PARSER, field, text, walk

NUMBER = r"(?:0[xX][0-9a-fA-F]+|[0-9]+)"
DEFINE = re.compile(r"^#[ \t]*define[ \t]+(\w+)[ \t]+([^\n]+)", re.M)
CAST = re.compile(r"\(\((const )?(u?int\d+_t)\s*\*\)\s*(.+)\)")
VIEW = re.compile(rf"\((\w+)\s*\+\s*(?:({NUMBER})|\((\w+)_ORG\s*-\s*(\w+)_ORG\))\)")
ADDRESS = re.compile(rf"case\s+({NUMBER})\s*:\s*return\s+&(\w+)\s*;")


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
        if not re.fullmatch(r"u?int\d+_t", ctype):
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
                count = (
                    int(size, 0) if re.fullmatch(NUMBER, size) else scalars.get(size)
                )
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
    cast = CAST.fullmatch(value)
    match = VIEW.fullmatch(cast[3] if cast else value)
    if match and (not match[4] or match[4] == match[1]):
        return match[1], match[2], match[3], cast
    return None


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
        ctype = cast[2] if cast else parent["type"]
        writable = not cast[1] if cast else parent["writable"]
        meta = label or name
        origin = scalars.get(meta + "_ORG")
        info = storage("view", ctype, scalars.get(meta + "_LEN"), writable, origin)
        info["base"] = base
        if offset is not None:
            info["offset"] = int(offset, 0)
        elif origin is not None and base + "_ORG" in scalars:
            info["offset"] = origin - scalars[base + "_ORG"]
        items[name] = info
        return info

    for name in defines:
        bind(name)


def promoted(node, items, base):
    """Link promoted scalar lvalues to the generated address-dispatch switch."""
    if re.fullmatch(
        r"\(\(uint16_t\)\(\w+\s*-\s*CODE_ORG\)\)",
        text(field(node, "condition")),
    ):
        for offset, name in ADDRESS.findall(text(field(node, "body"))):
            if name in items:
                items[name]["origin"] = (base + int(offset, 0)) & 65535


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


def infer(source: str, header: str) -> dict:
    """Return explicit storage and used header aliases.

    Array counts for views describe the emitted extent. Numeric aliases have
    the unsigned storage width required by their value. No absolute address
    is inferred from an offset into a potentially packed backing block.
    """
    defines = {k: v.strip() for k, v in DEFINE.findall(header.replace("\\\n", ""))}
    scalars = {k: int(v, 0) for k, v in defines.items() if re.fullmatch(NUMBER, v)}
    root = PARSER.parse(re.sub(r"\bCGEN_STORAGE\b", "", source).encode()).root_node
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
