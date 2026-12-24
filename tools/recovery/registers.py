"""Expose SID address literals and register-specific masks in reading copies."""

import re
from recovery.index_flow import operator
from recovery.indirect import functions
from recovery.layout_rewrite import extend_header, format_changes, unique
from recovery.layout_types import DEFINE
from recovery.record_fields import VOICE, sid, unwrap
from recovery.share_records import splice
from recovery.traversal import arguments, field, line, text

MASKS = {
    ("control", "|", 1): "SID_GATE_BIT",
    ("control", "&", 254): "SID_CLEAR_GATE_MASK",
    ("mode_volume", "|", 15): "SID_MAX_VOLUME",
    ("mode_volume", "&", 15): "SID_VOLUME_MASK",
    ("mode_volume", "&", 240): "SID_MODE_MASK",
}


def _literal(token):
    if re.fullmatch(r"0[xX][\da-fA-F]+|[1-9]\d*|0", token):
        return int(token, 0)
    return None


def _symbols(call, defines):
    addr, value = arguments(call)
    addr = unwrap(addr)
    indexed = addr.type == "binary_expression" and operator(addr) == "+"
    base = unwrap(field(addr, "left")) if indexed else addr
    token = text(base)
    address = _literal(defines.get(token, token))
    if address is None or not (dest := sid(base, defines)):
        return
    role = dest[0]
    if base.type == "number_literal":
        prefix = f"V{(address-0xD400)//7+1}_" if role in VOICE else ""
        yield base, "SID_" + prefix + role.upper()
    value = unwrap(value)
    if indexed or value.type != "binary_expression":
        return
    mask = unwrap(field(value, "right"))
    name = MASKS.get((role, operator(value), _literal(text(mask))))
    if name:
        yield mask, name


def rewrite(source, header):
    """Preserve the exact token and leave computed address offsets untouched."""
    taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
    defines = dict(DEFINE.findall(header + "\n" + source))
    names, sites, edits = {}, {}, []
    for fn in functions(source):
        if "io_write" in fn.bindings:
            continue
        for call in fn.nodes["call_expression"]:
            if (
                call.parent.type != "expression_statement"
                or text(field(call, "function")) != "io_write"
                or len(arguments(call)) != 2
            ):
                continue
            for node, role in _symbols(call, defines):
                key = role, text(node)
                if key not in names:
                    names[key] = unique(role, taken)
                name = names[key]
                sites.setdefault(name, []).append(line(node))
                edits.append((node.start_byte, node.end_byte, name))
    if edits:
        header = extend_header(
            header,
            {},
            [f"#define {name} {token}" for (_, token), name in names.items()],
        )
        source = format_changes(splice(source, edits), source)
    return source, header, {"sites": sites, "locals": {}}
