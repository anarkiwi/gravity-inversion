"""Recover named views of affine lane accesses in unsplit memory blocks."""

import re
from collections import defaultdict
from recovery.layout_types import DEFINE, NUMBER, storage
from recovery.traversal import field, text


def address(node, types, values):
    """Resolve origin-relative offsets in both physical and relocated views."""
    name = text(field(node, "argument"))
    if name not in types or types[name]["origin"] is None:
        return None
    index = field(node, "index")
    while index.type in ("cast_expression", "parenthesized_expression"):
        index = index.named_children[-1]
    match = re.fullmatch(r"(\w+)\s*\+\s*\w+(?:\s*-\s*(\w+))?", text(index))
    if not match or match[2] and match[2] != name + "_ORG":
        return None
    value = int(match[1], 0) if re.fullmatch(NUMBER, match[1]) else values.get(match[1])
    if value is None:
        return None
    start = types[name]["origin"]
    base = value if match[2] else value + start
    if base < start or types[name]["count"] and base >= start + types[name]["count"]:
        return None
    return base


def slices(funcs, types, header):
    """Map a read through an overlapping view to the corresponding written slice."""
    values = {
        k: int(v, 0) for k, v in DEFINE.findall(header) if re.fullmatch(NUMBER, v)
    }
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
