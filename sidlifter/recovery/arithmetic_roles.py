"""Recover byte recurrence roles without treating arithmetic as a copy."""

from collections import defaultdict
from bisect import bisect_left
from sidlifter.recovery.global_roles import Flow, base, emit, hardware, propagate
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.record_fields import FILTER, VOICE, copies, unwrap
from sidlifter.recovery.spelling import member, recovered
from sidlifter.recovery.state_fields import source, adjustments
from sidlifter.recovery.traversal import field, line, text, walk
from sidlifter.recovery.typed_views import number

DOMAINS = {*VOICE[:5], "pulse_width_bits", *FILTER}
#: The members of a pitch table's layout.
PITCH = {
    "freq_index": "frequency_index",
    "freq_lo": "frequency_lo",
    "freq_hi": "frequency_hi",
}


def pitch(name):
    """What the member of a pitch table a name spells holds, None of other names."""
    layout, kind, count = member(name) or ("stream", "", "")
    return None if count or layout.startswith("stream") else PITCH.get(kind)


def domain(node):
    """Recognize a recovered register or a pitch-table subscript."""
    name = base(node)
    return recovered(name, DOMAINS) or pitch(name)


def binary(node, defs):
    """Resolve immutable snapshots and byte-preserving groupings."""
    node = source(node, defs)
    if node.type == "cast_expression" and text(field(node, "type")) == "uint8_t":
        node = source(field(node, "value"), defs)
    if node.type != "binary_expression":
        return None
    return (
        operator(node),
        source(field(node, "left"), defs),
        source(field(node, "right"), defs),
    )


def writes(fn):
    """Index writes to each object independently of row spelling."""
    positions = defaultdict(list)
    for kind in ("assignment_expression", "update_expression"):
        for n in fn.nodes[kind]:
            positions[base(field(n, "left") or field(n, "argument"))].append(
                n.start_byte
            )
    return {key: sorted(offsets) for key, offsets in positions.items()}


def stable(positions, left, read, store):
    """Reject intervening writes to storage or to any component of its index."""
    if text(left) != text(read):
        return False
    for node in walk(left):
        if node.type in ("assignment_expression", "update_expression"):
            return False
        if node.type == "call_expression" and not base(node).startswith("column_"):
            return False
        if node.type == "identifier":
            offsets = positions.get(text(node), ())
            idx = bisect_left(offsets, read.end_byte)
            if idx < len(offsets) and offsets[idx] < store.start_byte:
                return False
    return True


def constant(node, symbols):
    """Read integer literals and direct numeric definitions."""
    val = text(node)
    if node.type == "number_literal":
        val = val.rstrip("uUlL")
    return number(symbols.get(val, val), {})


def update(positions, store, defs, symbols):
    """Match x = x op y, including explicitly wrapped accumulators."""
    left = field(store, "left")
    assignment = operator(store)
    if assignment in ("+=", "-=", "&=", "|=", "^="):
        return left, assignment[0], source(field(store, "right"), defs), False
    parts = binary(field(store, "right"), defs)
    if not parts:
        return None
    op, a, b = parts
    wrap = False
    if op == "&":
        mask = constant(b, symbols)
        inner = binary(a, defs)
        if mask and not mask & (mask + 1) and inner and inner[0] in ("+", "-"):
            op, a, b = inner
            wrap = True
    if op not in ("+", "-", "&", "|", "^"):
        return None
    if not stable(positions, left, a, store):
        if op == "-" or not stable(positions, left, b, store):
            return None
        b = a
    if text(b) == text(left):
        return None
    return left, op, b, wrap


def masked_field(expr, defs, symbols):
    """Recover bit slices from one named table field and a contiguous mask."""
    parts = binary(expr, defs)
    if not parts or parts[0] != "&":
        return None
    _, value, right = parts
    mask = constant(right, symbols)
    if not mask or not 0 < mask < 255:
        return None
    start = (mask & -mask).bit_length() - 1
    width = mask.bit_count()
    if mask != ((1 << width) - 1) << start:
        return None
    shift = binary(value, defs)
    if shift and shift[0] in (">>", "<<"):
        count = constant(shift[2], symbols)
        if count is None:
            return None
        start += count if shift[0] == ">>" else -count
        value = shift[1]
    field_name = base(value).removeprefix("read_")
    if (
        start < 0
        or start + width > 8
        or not (column := member(field_name))
        or column[1] not in ("value", "field", "col")
        or not column[2]
    ):
        return None
    suffix = f"bit{start}" if width == 1 else f"bits{start}_to_{start+width-1}"
    return f"{field_name}_{suffix}"


def split_sum(fn, store, defs, symbols):
    """A retained remainder and the matching quotient identify fractional carry."""
    expr = unwrap(field(store, "right"))
    if expr.type != "binary_expression" or operator(expr) != "&":
        return False
    var = text(field(expr, "left"))
    if var not in defs:
        return False
    mask = constant(field(expr, "right"), symbols)
    return bool(
        mask
        and any(
            n.parent.type == "binary_expression"
            and operator(n.parent) == ">>"
            and field(n.parent, "left") == n
            and constant(field(n.parent, "right"), symbols) == mask.bit_length()
            for n in fn.ids[var]
        )
    )


def choose(roles):
    """Join opposite directions without losing register or operand identity."""
    if len(roles) == 1:
        return next(iter(roles))
    if roles <= {"up_counter", "down_counter", "accumulator"}:
        return "accumulator" if "accumulator" in roles else "counter"
    if "wrapped_counter" in roles and roles <= {
        "wrapped_counter",
        "up_counter",
        "down_counter",
    }:
        return "wrapped_counter"
    domains = {r.rsplit("_", 1)[0] for r in roles if "_" in r}
    if len(domains) == 1 and all(
        r.endswith(("_increment", "_decrement", "_offset", "_subtrahend"))
        for r in roles
    ):
        return next(iter(domains)) + "_delta"
    normalized = set()
    for role in roles:
        *stem, last = role.split("_")
        way = last in ("increment", "decrement")
        normalized.add("_".join([*stem, "step"]) if way else role)
    return next(iter(normalized)) if len(normalized) == 1 else None


class Arithmetic:
    """Separate evidence about a destination from evidence about its inputs."""

    def __init__(self, flow):
        self.flow = flow
        self.dest = defaultdict(set)
        self.inputs = defaultdict(set)

    def mark(self, fn, node, role, site, direct=False):
        """Only assign value roles to actual byte storage or tracked temporaries."""
        key = self.flow.key(fn, node)
        if key:
            bucket = self.dest if direct else self.inputs
            bucket[key].add((role, line(site)))

    def recurrence(self, fn, store, parts, defs):
        """Accumulators, steps and masks have different transfer rules."""
        left, op, operand, wrap = parts
        target = domain(left)
        prefix = target + "_" if target else ""
        if op in ("+", "-"):
            unit = constant(operand, self.flow.symbols) == 1
            kind = "up_counter" if op == "+" else "down_counter"
            if wrap:
                kind = "wrapped_counter" if unit else "wrapped_accumulator"
                if split_sum(fn, store, defs, self.flow.symbols):
                    kind = "fractional_accumulator"
            elif not unit:
                kind = "accumulator"
            self.mark(fn, left, kind, store, True)
            if wrap:
                prefix = kind + "_"
            self.mark(
                fn, operand, prefix + ("increment" if op == "+" else "decrement"), store
            )
        else:
            kind = {"&": "mask", "|": "set_bits", "^": "toggle_bits"}[op]
            self.mark(fn, operand, prefix + kind, store)
            self.mark(fn, left, "bit_state", store, True)

    def offset(self, fn, value, role, defs):
        """Identify the operand added to a known base, never choose between peers."""
        parts = binary(value, defs)
        if not parts or parts[0] not in ("+", "-", "&", "|", "^"):
            return
        op, a, b = parts
        if role == "frequency_index" and op not in ("+", "-"):
            return
        known_a, known_b = domain(a) == role, domain(b) == role
        if not (known_a or known_b):
            known_a, known_b = (
                (member(base(n)) or ("", ""))[1]
                in ("field", "col", "value", "freq_lo", "freq_hi")
                for n in (a, b)
            )
        if known_a == known_b:
            return
        if known_b:
            if op == "-":
                return
            b = a
        suffix = {
            "+": "offset",
            "-": "subtrahend",
            "&": "mask",
            "|": "set_bits",
            "^": "toggle_bits",
        }[op]
        self.mark(fn, b, role + "_" + suffix, value)

    def stores(self, fn, defs):
        """Find arithmetic recurrences and masked field loads."""
        positions = writes(fn)
        for expr in fn.nodes["update_expression"]:
            kind = "up_counter" if operator(expr) == "++" else "down_counter"
            self.mark(fn, field(expr, "argument"), kind, expr, True)
        for store in fn.nodes["assignment_expression"]:
            if operator(store) not in ("=", "+=", "-=", "&=", "|=", "^="):
                continue
            parts = update(positions, store, defs, self.flow.symbols)
            role = domain(field(store, "left"))
            if parts:
                self.recurrence(fn, store, parts, defs)
            elif role:
                self.offset(fn, field(store, "right"), role, defs)
            else:
                label = masked_field(field(store, "right"), defs, self.flow.symbols)
                if label:
                    self.mark(fn, field(store, "left"), label, store, True)

    def collect(self, fn):
        """Analyze writes, arithmetic at hardware outputs and table indices."""
        defs = copies(fn)
        for name, role, expr in adjustments(fn, defs):
            if name in self.flow.names:
                stem, direction, part = role.rsplit("_", 2)
                key = self.flow.positions.get(name, name)
                self.inputs[key].add((f"{stem}_{part}_{direction}", line(expr)))
        self.stores(fn, defs)
        for decl in fn.nodes["init_declarator"]:
            if domain(field(decl, "declarator")) == "frequency_index":
                self.offset(fn, field(decl, "value"), "frequency_index", defs)
        for node in fn.nodes["subscript_expression"]:
            if pitch(base(node)):
                self.offset(fn, field(node, "index"), "frequency_index", defs)
        for value, role in hardware(fn, self.flow.symbols, self.flow.lanes):
            self.offset(fn, value, role, defs)

    def infer(self, previous=None):
        """Propagate arithmetic operands only over proven whole-byte copies."""
        if previous is None:
            previous = self.flow.infer()
        for fn in self.flow.funcs.values():
            self.collect(fn)
        inputs = propagate(self.flow.graph.reverse, self.inputs)
        result = {}
        for name in sorted(self.flow.names):
            key = self.flow.positions.get(name, name)
            direct = self.dest[key]
            uses = inputs[key]
            if not uses and not direct:
                continue
            role = choose({r for r, _ in uses or direct})
            if name in previous and previous[name]["role"] is None:
                role = None
            result[name] = {
                "role": role,
                "updates": sorted(direct),
                "uses": sorted(uses),
            }
        return result


def rewrite(source_text, header, arrays=None):
    """Apply arithmetic evidence without changing storage, widths or operations."""
    flow = Flow(source_text, header, arrays)
    return emit(source_text, header, flow, Arithmetic(flow).infer())
