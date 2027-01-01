"""Name generated static helpers by direct SID writes and state stores."""

from c_clearly.legible import opaque

from sidlifter.csyntax import defines, names as mentioned, numbered
from sidlifter.recovery.cellflow import Unit, group
from sidlifter.recovery.global_roles import base, hardware, voice_registers
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.indirect import translation_unit
from sidlifter.recovery.layout_rewrite import extend_header, format_changes, unique
from sidlifter.recovery.record_fields import FILTER, VOICE, unwrap
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import position, recovered
from sidlifter.recovery.state_fields import cell, word
from sidlifter.recovery.traversal import field, line, text

STATES = {*VOICE, *FILTER, "countdown"}


def generated(name):
    """Whether the lifter named a helper by its number or its place in play."""
    return numbered(name.partition("_")[0], "f") or (name + "_").startswith(
        ("cgen_play_update_", "cgen_play_write_")
    )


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
        role = group({register for _, register in writes})
        if role and len(writes) == io and "io_write" not in fn.bindings:
            return "write_" + role, sorted({line(value) for value, _ in writes})
        return None
    stores = {}
    for node in fn.nodes["assignment_expression"]:
        name = base(field(node, "left"))
        if name not in fn.bindings and (
            found := recovered(name, STATES) or position(name)
        ):
            stores[node] = found
    role = group(set(stores.values()))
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
    taken = mentioned(source, header)
    symbols = defines(header, source)
    lanes = voice_registers(source)
    names, evidence = {}, {}
    unit = Unit(source, header)
    for name, fn in funcs.items():
        if not generated(name) or name in symbols:
            continue
        if not any(text(n) == "static" for n in fn.body.parent.named_children):
            continue
        action = _action(fn, symbols, lanes)
        role = unit.action(unit.funcs[name])
        if role and not (action and action[0].startswith(("add_", "subtract_"))):
            action = role, unit.lines(unit.funcs[name])
        if action:
            role, sites = action
            names[name] = unique(role, taken)
            evidence[name] = {"action": role, "lines": sites}
    edits = [
        (n.start_byte, n.end_byte, names[text(n)])
        for n in _sites(root, funcs)
        if text(n) in names
    ]
    labels = {}
    for fn in unit.funcs.values():
        if found := _labels(unit, fn):
            labels[fn.name] = found
            edits.extend(
                (n.start_byte, n.end_byte, found[text(n)])
                for n in fn.nodes["statement_identifier"]
                if text(n) in found
            )
    if edits:
        source = format_changes(splice(source, edits), source)
        header = extend_header(header, names, [])
    return source, header, {"aliases": names, "evidence": evidence, "locals": labels}


def _labels(unit, fn):
    """Name anonymous labels by the transition between them and the next label."""
    marks = sorted(fn.nodes["labeled_statement"], key=lambda n: n.start_byte)
    taken = set(fn.ids) | {text(field(n, "label")) for n in marks}
    names = {}
    for i, node in enumerate(marks):
        label = text(field(node, "label"))
        ends = [n.start_byte for n in marks[i + 1 :]] + [node.parent.end_byte]
        if opaque([label]) and (role := unit.action(fn, [(node.start_byte, ends[0])])):
            names[label] = unique(role, taken)
    return names
