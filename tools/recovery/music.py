"""Infer musical units for paired SID words and their arithmetic operands."""

from collections import defaultdict
import re

from recovery.index_flow import operator
from recovery.indirect import functions
from recovery.layout_rewrite import extend_header, format_changes, unique
from recovery.record_fields import copies, unwrap
from recovery.share_records import splice
from recovery.state_fields import cell, word
from recovery.traversal import field, line, text

PAIR = re.compile(r"(?:(?:voice|saved|stored)_(frequency|pulse_width)|rows\d+_freq)_lo")


def _bindings(fn):
    """Only edit standalone declarations whose names cannot escape or be shadowed."""
    for init in fn.nodes["init_declarator"]:
        decl = init.parent
        name = text(field(init, "declarator"))
        ctype = text(field(decl, "type"))
        if (
            ctype in ("uint8_t", "uint16_t")
            and len(decl.children_by_field_name("declarator")) == 1
            and fn.unique_scalar(name, ctype)
            and not fn.writes[name]
        ):
            yield name, init


def _sum(expr):
    """Keep explicit word wrapping in the output expression."""
    if expr.type == "cast_expression" and text(field(expr, "type")) == "uint16_t":
        expr = unwrap(field(expr, "value"))
    if expr.type == "binary_expression" and operator(expr) in ("+", "-"):
        a, b = (text(unwrap(field(expr, side))) for side in ("left", "right"))
        yield a, b
        if operator(expr) == "+":
            yield b, a


def _stable(fn, lane):
    """A repeated index spelling must denote the same lane at both reads."""
    return lane.isdecimal() or (
        not fn.writes[lane]
        and any(fn.unique_scalar(lane, width) for width in ("uint8_t", "uint16_t"))
    )


def _words(bindings):
    for name, init in bindings.items():
        if text(field(init.parent, "type")) == "uint16_t":
            yield name, unwrap(field(init, "value"))


def _writebacks(fn, bindings, defs, roles):
    """Match an inline accumulator to its low-byte destination in the next statement."""
    for name, init in bindings.items():
        stmt = init.parent.next_named_sibling
        if not stmt or stmt.type != "expression_statement":
            continue
        store = stmt.named_children[0]
        if (
            store.type != "assignment_expression"
            or operator(store) != "="
            or text(field(store, "right")) != name
        ):
            continue
        low, lane = cell(field(store, "left"))
        match = PAIR.fullmatch(low)
        if not match or not match[1] or not _stable(fn, lane):
            continue
        expr = unwrap(field(init, "value"))
        wide = text(field(init.parent, "type")) == "uint16_t"
        while expr.type == "binary_expression" and operator(expr) in ("+", "-"):
            for side in (("left", "right") if operator(expr) == "+" else ("left",)):
                operand = unwrap(field(expr, side))
                if (
                    word(operand, defs) == (low, low[:-2] + "hi", lane)
                    if wide
                    else cell(operand) == (low, lane)
                ):
                    roles[name].add(match[1] + ("_word" if wide else "_lo"))
            expr = unwrap(field(expr, "left"))


def _infer(fn, bindings):
    """Distinguish table subscripts, word values and same-lane adjustments."""
    defs = copies(fn)
    values, operands = {}, {}
    roles = defaultdict(set)
    dependencies = {}
    for name, expr in _words(bindings):
        pair = word(expr, defs)
        if pair:
            low, high, lane = pair
            if not _stable(fn, lane):
                continue
            match = PAIR.fullmatch(low)
            if match and high == low[:-2] + "hi":
                stem = match[1] or "frequency"
                values[name] = stem, lane
                roles[name].add(stem + "_word")
                if not match[1] and lane in bindings:
                    roles[lane].add("frequency_index")
            elif low != high and all(
                re.fullmatch(r"array\d+|[RCB]\d+", s) for s in (low, high)
            ):
                operands[name] = lane, None
            elif high == low[:-2] + "hi" and (
                step := re.fullmatch(
                    r"(?:saved|stored)_(frequency|pulse_width)_(?:increment|decrement|offset)_lo",
                    low,
                )
            ):
                operands[name] = lane, step[1]
            continue
        for value, delta in _sum(expr):
            if value in values and delta in operands:
                stem, lane = values[value]
                if operands[delta] not in ((lane, None), (lane, stem)):
                    continue
                roles[delta].add(stem + "_delta")
                roles[name].add(stem + "_word")
                dependencies[name] = value, delta
                values[name] = stem, lane
    for name, inputs in dependencies.items():
        if any(len(roles[key]) != 1 for key in inputs):
            roles[name].clear()
    _writebacks(fn, bindings, defs, roles)
    return roles


def rewrite(source, header):
    """Render scoped names and exact-width type aliases in the reading pair."""
    taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
    edits, aliases, types, evidence, names = [], {}, {}, {}, {}
    for fn in functions(source):
        bindings = dict(_bindings(fn))
        roles = _infer(fn, bindings)
        occupied = taken.copy()
        for name, options in roles.items():
            init = bindings[name]
            evidence.setdefault(fn.name, {})[name] = {
                "line": line(init),
                "roles": sorted(options),
            }
            if len(options) != 1:
                continue
            role = next(iter(options))
            node = field(init.parent, "type")
            key = role, text(node)
            if key not in aliases:
                aliases[key] = unique("sid_" + role + "_t", taken)
                types[aliases[key]] = text(node)
            edits.append((node.start_byte, node.end_byte, aliases[key]))
            if re.fullmatch(r"v\d+", name):
                new = unique(role, occupied)
                names.setdefault(fn.name, {})[name] = new
                edits.extend((n.start_byte, n.end_byte, new) for n in fn.ids[name])
    if types:
        header = extend_header(
            header, {}, [f"#define {k} {v}" for k, v in types.items()]
        )
    return (
        format_changes(splice(source, edits), source),
        header,
        {"locals": names, "types": types, "evidence": evidence},
    )
