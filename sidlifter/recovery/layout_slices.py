"""Recover named views of affine lane accesses in unsplit memory blocks."""

from collections import defaultdict
from sidlifter.csyntax import integer
from sidlifter.recovery.layout_types import integers, storage
from sidlifter.recovery.traversal import field, text


def address(node, types, values):
    """Resolve origin-relative offsets in both physical and relocated views."""
    name = text(field(node, "argument"))
    if name not in types or types[name]["origin"] is None:
        return None
    index = field(node, "index")
    while index.type in ("cast_expression", "parenthesized_expression"):
        index = index.named_children[-1]
    absolute = text(field(index, "operator")) == "-"
    if absolute:
        if text(field(index, "right")) != name + "_ORG":
            return None
        index = field(index, "left")
    first = text(field(index, "left"))
    if text(field(index, "operator")) != "+" or field(index, "right").child_count:
        return None
    value = integer(first)
    value = values.get(first) if value is None else value
    if value is None:
        return None
    start = types[name]["origin"]
    base = value if absolute else value + start
    if base < start or types[name]["count"] and base >= start + types[name]["count"]:
        return None
    return base


def slices(funcs, types, header):
    """Map a read through an overlapping view to the corresponding written slice."""
    values = integers(header)
    locations = defaultdict(list)
    stores = defaultdict(set)
    for fn in funcs.values():
        for node in fn.nodes["subscript_expression"]:
            offset = address(node, types, values)
            if offset is not None:
                locations[offset].append(node)
                if (
                    node.parent.type == "assignment_expression"
                    and node == field(node.parent, "left")
                ) or node.parent.type == "update_expression":
                    stores[offset].add(text(field(node, "argument")))
    aliases = {}
    for base, targets in stores.items():
        if len(targets) != 1:
            continue
        parent = next(iter(targets))
        name = f"{parent}[0x{base:X} + lane - {parent}_ORG]"
        types[name] = storage("slice", types[parent]["type"], None, True, base)
        types[name]["base"] = parent
        aliases.update(dict.fromkeys(locations[base], name))
    return aliases
