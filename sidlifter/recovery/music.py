"""Infer musical units for paired SID words and their arithmetic operands."""

from collections import defaultdict

from sidlifter.csyntax import names as mentioned, numbered, state_array
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.indirect import functions
from sidlifter.recovery.layout_rewrite import extend_header, format_changes, unique
from sidlifter.recovery.record_fields import copies, unwrap
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import WORDS, member
from sidlifter.recovery.state_fields import cell, word
from sidlifter.recovery.traversal import field, line, text

#: The low byte of a voice's word or its copy, by the word's name.
PAIRS = {f"{p}_{word}_lo": word for p in ("voice", "saved", "stored") for word in WORDS}
#: The low byte of what a voice's word is moved by.
STEPS = {
    f"{prefix}_{word}_{step}_lo": word
    for prefix in ("saved", "stored")
    for word in WORDS
    for step in ("increment", "decrement", "offset")
}


def low_byte(name):
    """Whether a name spells the low byte of a voice's or a pitch table's word."""
    layout, *kind = member(name) or ("",)
    return name in PAIRS or (layout.startswith("rows") and kind == ["freq_lo", ""])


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


def _binary(expr, op):
    """Match a binary operation without looking through narrowing casts."""
    expr = unwrap(expr)
    if expr.type == "binary_expression" and operator(expr) == op:
        return tuple(unwrap(field(expr, side)) for side in ("left", "right"))
    return None


def _adjustment(fn, expr, lane):
    """An inline little-endian adjustment, optionally followed by a carry input."""
    if addition := _binary(expr, "+"):
        expr = addition[0]
    if not (parts := _binary(expr, "|")):
        return None
    lo, shifted = parts
    shift = _binary(shifted, "<<")
    if not shift or text(shift[1]) != "8":
        return None
    cast = shift[0]
    if cast.type != "cast_expression" or text(field(cast, "type")) != "uint16_t":
        return None
    hi = unwrap(field(cast, "value"))
    if text(lo) != text(hi) and all(fn.unique_byte(text(n)) for n in (lo, hi)):
        return expr, lo, hi
    if all(
        cell(n)[1] == lane and cell(n)[0].isidentifier() and not low_byte(cell(n)[0])
        for n in (lo, hi)
    ) and cell(lo) != cell(hi):
        return expr, lo, hi
    return None


def _chains(bindings, defs):
    """Join byte results through the exact carry or borrow used by the high byte."""
    values = {n: defs[n] for n in bindings if n in defs}
    differences = defaultdict(list)
    for name, expr in values.items():
        if pair := _binary(expr, "-"):
            differences[tuple(map(text, pair))].append(name)
    for high, expr in values.items():
        if (diff := _binary(expr, "-")) and (add := _binary(diff[1], "+")):
            flag = text(add[1])
            if flag in values and (test := _binary(values[flag], ">")):
                y, x = map(text, test)
                lows = differences.get((x, y), ())
                if len(lows) == 1:
                    yield high, lows[0], flag, "borrow", (
                        (x, text(diff[0])),
                        (y, text(add[0])),
                    )
        if (total := _binary(expr, "+")) and (add := _binary(total[0], "+")):
            flag = text(total[1])
            if flag in values and (test := _binary(values[flag], "<")):
                low = text(test[0])
                if low in values and (pair := _binary(values[low], "+")):
                    parts = tuple(map(text, pair))
                    if text(test[1]) in parts:
                        yield high, low, flag, "carry", tuple(
                            zip(parts, map(text, add))
                        )


def _split(fn, bindings, defs, roles):
    """Require one pair of immutable snapshots from a known SID word."""
    for high, low, flag, bit, pairs in _chains(bindings, defs):
        inputs = {n for pair in pairs for n in pair}
        if len(inputs) != 4 or not inputs <= defs.keys():
            continue
        if not all(
            bindings[n].parent.parent == bindings[high].parent.parent
            for n in (low, flag)
        ):
            continue
        for first, second in pairs:
            base, lane = cell(unwrap(defs[first]))
            if (
                low_byte(base)
                and _stable(fn, lane)
                and cell(unwrap(defs[second])) == (base[:-2] + "hi", lane)
            ):
                stem = PAIRS.get(base, "frequency")
                result = "difference" if bit == "borrow" else "sum"
                roles[flag].add(stem + "_" + bit)
                roles[low].add(f"{stem}_{result}_lo")
                roles[high].add(f"{stem}_{result}_hi")


def _writebacks(fn, bindings, defs, roles):
    """Match an inline accumulator to its low-byte destination in the next statement."""
    deltas = {}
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
        if low not in PAIRS or not _stable(fn, lane):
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
                    roles[name].add(PAIRS[low] + ("_word" if wide else "_lo"))
                    other = unwrap(field(expr, "right" if side == "left" else "left"))
                    if wide and (parts := _adjustment(fn, other, lane)):
                        deltas[name] = PAIRS[low], parts
            expr = unwrap(field(expr, "left"))
    return deltas


def _infer(fn, bindings, arrays):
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
            if low_byte(low) and high == low[:-2] + "hi":
                stem = PAIRS.get(low, "frequency")
                values[name] = stem, lane
                roles[name].add(stem + "_word")
                if low not in PAIRS and lane in bindings:
                    roles[lane].add("frequency_index")
            elif low != high and all(
                state_array(s, arrays) or numbered(s, "R", "C", "B")
                for s in (low, high)
            ):
                operands[name] = lane, None
            elif high == low[:-2] + "hi" and low in STEPS:
                operands[name] = lane, STEPS[low]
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
    _split(fn, bindings, defs, roles)
    return roles, _writebacks(fn, bindings, defs, roles)


def _delta_edits(delta, macros, taken):
    """Leave both byte operands available for scoped renames."""
    stem, (expr, lo, hi) = delta
    if stem not in macros:
        macros[stem] = unique("sid_" + stem + "_delta", taken)
    while (
        expr.parent.type == "parenthesized_expression"
        and len(expr.parent.named_children) == 1
    ):
        expr = expr.parent
    yield expr.start_byte, lo.start_byte, macros[stem] + "("
    yield lo.end_byte, hi.start_byte, ", "
    yield hi.end_byte, expr.end_byte, ")"


def _typed(value, role, aliases, taken):
    """Give a binding the type alias of its role at its declared width."""
    node = field(value.parent, "type")
    key = role, text(node)
    if key not in aliases:
        aliases[key] = unique("sid_" + role + "_t", taken)
    return node.start_byte, node.end_byte, aliases[key]


def rewrite(source, header, arrays=None):
    """Render scoped names and exact-width type aliases in the reading pair."""
    taken = mentioned(source, header)
    edits, aliases, evidence, names = [], {}, {}, {}
    macros = {}
    for fn in functions(source):
        bindings = dict(_bindings(fn))
        roles, deltas = _infer(fn, bindings, arrays)
        occupied = taken.copy()
        for name, options in roles.items():
            evidence.setdefault(fn.name, {})[name] = {
                "line": line(bindings[name]),
                "roles": sorted(options),
            }
            if len(options) != 1:
                continue
            (role,) = options
            edits.append(_typed(bindings[name], role, aliases, taken))
            if name in deltas:
                edits.extend(_delta_edits(deltas[name], macros, taken))
            if numbered(name, "c", "v"):
                local = names.setdefault(fn.name, {})
                local[name] = unique(role, occupied)
                edits.extend(
                    (n.start_byte, n.end_byte, local[name]) for n in fn.ids[name]
                )
    types = {alias: width for (_, width), alias in aliases.items()}
    if types:
        header = extend_header(
            header,
            {},
            [f"#define {k} {v}" for k, v in types.items()]
            + [
                f"#define {macro}(lo, hi) ((lo) | ((uint16_t)(hi) << 8))"
                for macro in macros.values()
            ],
        )
    return (
        format_changes(splice(source, edits), source),
        header,
        {"locals": names, "types": types, "evidence": evidence},
    )
