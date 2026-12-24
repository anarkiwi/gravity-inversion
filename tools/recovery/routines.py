"""Name generated static helpers by direct SID writes and state stores."""

import re

from recovery.global_roles import LANE, base, hardware
from recovery.index_flow import operator
from recovery.indirect import translation_unit
from recovery.layout_rewrite import extend_header, format_changes, unique
from recovery.layout_types import DEFINE
from recovery.record_fields import FILTER, VOICE, unwrap
from recovery.share_records import splice
from recovery.state_fields import cell, word
from recovery.traversal import field, line, text

HELPER = re.compile(r"(?:f\d+|cgen_play_(?:update|write_\w+))(?:_\w+)?")
STATE = re.compile(
    r"(?:(?:voice|stored|saved)_)?("
    + "|".join((*VOICE, *FILTER))
    + r"|countdown|(?:rows|stream)\d+_pos(?:_\d+)?)(?:_bits)?(?:_\d+)?"
)


def _summary(roles):
    """Group only register combinations with a shared operation."""
    if len(roles) == 1:
        return next(iter(roles))
    if roles:
        for stem in ("frequency", "pulse_width", "cutoff"):
            if roles == {stem + "_lo", stem + "_hi"}:
                return stem
        if roles == {"attack_decay", "sustain_release"}:
            return "envelope"
        if roles <= set(VOICE):
            return "voice_registers"
        if roles <= set(FILTER):
            return "filter_registers"
    return None


def _update(store, role):
    """Identify the direction of a typed word immediately saved to its low byte."""
    stmt = store.parent
    decl = stmt.prev_named_sibling
    if (
        role not in ("frequency_lo", "pulse_width_lo")
        or stmt.type != "expression_statement"
        or not decl
        or decl.type != "declaration"
    ):
        return "update"
    init = field(decl, "declarator")
    if (
        not init
        or init.type != "init_declarator"
        or text(field(init, "declarator")) != text(field(store, "right"))
        or text(field(decl, "type")) != f"sid_{role.removesuffix('_lo')}_word_t"
    ):
        return "update"
    expr = unwrap(field(init, "value"))
    low, lane = cell(field(store, "left"))
    operation = operator(expr)
    while (
        expr.type == "binary_expression"
        and operation in ("+", "-")
        and operator(expr) == operation
    ):
        left = unwrap(field(expr, "left"))
        if word(left, {}) == (low, low[:-2] + "hi", lane):
            return "add" if operation == "+" else "subtract"
        expr = left
    return "update"


def _action(fn, symbols, lanes):
    writes = list(hardware(fn, symbols, lanes))
    io = sum(base(c) == "io_write" for c in fn.nodes["call_expression"])
    if io:
        role = _summary({register for _, register in writes})
        if role and len(writes) == io and "io_write" not in fn.bindings:
            return "write_" + role, sorted({line(value) for value, _ in writes})
        return None
    stores = {}
    for node in fn.nodes["assignment_expression"]:
        name = base(field(node, "left"))
        match = STATE.fullmatch(name)
        if name not in fn.bindings and match:
            stores[node] = match[1]
    role = _summary(set(stores.values()))
    if not role:
        return None
    verb = _update(next(iter(stores)), role) if len(stores) == 1 else "update"
    if verb != "update":
        role = role.removesuffix("_lo")
    return verb + "_" + role.replace("_registers", "_state"), sorted(
        {line(node) for node in stores}
    )


def _sites(root, funcs):
    """Include file-scope prototypes, definitions and unshadowed direct calls."""
    for node in root.named_children:
        if node.type in ("declaration", "function_definition"):
            for decl in node.children_by_field_name("declarator"):
                if decl.type == "function_declarator":
                    yield field(decl, "declarator")
    for fn in funcs.values():
        for call in fn.nodes["call_expression"]:
            target = field(call, "function")
            if text(target) not in funcs or text(target) in fn.bindings:
                continue
            node = call.parent
            while node.type not in ("argument_list", "function_definition"):
                node = node.parent
            if node.type == "function_definition":
                yield target


def rewrite(source, header):
    """Keep original function symbols through private header aliases."""
    root, funcs = translation_unit(source)
    taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
    symbols = dict(DEFINE.findall(header + "\n" + source))
    lanes = {name: VOICE[int(v, 0) - 0xD400] for name, v in LANE.findall(source)}
    names, evidence = {}, {}
    for name, fn in funcs.items():
        if not HELPER.fullmatch(name) or name in symbols:
            continue
        if not any(text(n) == "static" for n in fn.body.parent.named_children):
            continue
        if action := _action(fn, symbols, lanes):
            role, sites = action
            names[name] = unique(role, taken)
            evidence[name] = {"action": role, "lines": sites}
    if names:
        edits = [
            (n.start_byte, n.end_byte, names[text(n)])
            for n in _sites(root, funcs)
            if text(n) in names
        ]
        source = format_changes(splice(source, edits), source)
        header = extend_header(header, names, [])
    return source, header, {"aliases": names, "evidence": evidence, "locals": {}}
