"""Infer roles of persistent byte columns from later uses in generated C."""

from collections import defaultdict, deque
from sidlifter.csyntax import blocks, names as mentioned, numbered, state_array
from sidlifter.recovery.indirect import functions
from sidlifter.recovery.index_flow import halves, operator
from sidlifter.recovery.layout_rewrite import unique, extend_header, format_changes
from sidlifter.recovery.layout_types import pointer
from sidlifter.recovery.record_fields import (
    copies,
    unwrap,
    voice,
    trace,
    reader_edits,
    outputs,
    sid,
)
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import record_reader
from sidlifter.recovery.traversal import arguments, field, line, text
from sidlifter.recovery.typed_views import Storage


def columns(header, arrays=None):
    """Group byte views by physical base without merging overlapping spans."""
    storage = Storage(header, blocks(header))
    for key, value in storage.defs.items():
        spec = pointer(value)
        if spec and spec.cast and spec.cast.type == "uint8_t":
            storage.defs[key] = spec.cast.place
    return {
        key: base
        for key in storage.defs
        if state_array(key, arrays) and (base := storage.resolve(key))
    }


def source(node, defs):
    """Follow only immutable local snapshots."""
    node = unwrap(node)
    while node.type == "identifier" and text(node) in defs:
        value = defs[text(node)]
        if value.end_byte > node.start_byte:
            break
        node = unwrap(value)
    return node


def cell(node):
    """Return the column name and unmodified row expression."""
    if node.type == "subscript_expression":
        return text(field(node, "argument")), text(field(node, "index"))
    return "", ""


def word(node, defs):
    """Identify two byte columns in the same row combined little-endian."""
    expr = source(node, defs)
    pair = halves(expr)
    if pair and operator(expr) == "|":
        lo, hi = pair
        hi = unwrap(hi)
        if hi.type == "cast_expression" and text(field(hi, "type")) == "uint16_t":
            a, i = cell(source(lo, defs))
            b, j = cell(source(field(hi, "value"), defs))
            if i and i == j:
                return a, b, i
    return None


def output_offset(node, stem, lane):
    """Identify an addition feeding the high-byte register write."""
    while node.parent.type in ("cast_expression", "parenthesized_expression"):
        node = node.parent
    shift = node.parent
    if (
        shift.type != "binary_expression"
        or operator(shift) != ">>"
        or field(shift, "left") != node
        or text(field(shift, "right")) != "8"
        or shift.parent.type != "argument_list"
    ):
        return False
    call = shift.parent.parent
    if text(field(call, "function")) != "io_write" or len(arguments(call)) != 2:
        return False
    addr, value = arguments(call)
    return value == shift and sid(addr, {}) in (
        (stem + "_hi", lane),
        (stem + "_hi", ""),
    )


def adjustments(fn, defs):
    """Link a word operand to a matching frequency or pulse-width operation."""
    for node in fn.nodes["binary_expression"]:
        op = operator(node)
        if op not in ("+", "-"):
            continue
        left, right = (word(field(node, side), defs) for side in ("left", "right"))
        if not left or not right or left[2] != right[2]:
            continue
        for target, step in (
            [(left, right), (right, left)] if op == "+" else [(left, right)]
        ):
            stem = target[0].removeprefix("voice_").removesuffix("_lo")
            if stem in ("frequency", "pulse_width") and target[:2] == (
                f"voice_{stem}_lo",
                f"voice_{stem}_hi",
            ):
                role = stem + ("_increment" if op == "+" else "_decrement")
                if op == "+" and output_offset(node, stem, target[2]):
                    role = stem + "_offset"
                yield step[0], role + "_lo", node
                yield step[1], role + "_hi", node


def sid_views(fn, defs):
    """Require paired nibble shifts to recognize packed pulse width."""
    shifts = defaultdict(dict)
    for call in fn.nodes["call_expression"]:
        if text(field(call, "function")) != "io_write" or len(arguments(call)) != 2:
            continue
        addr, value = arguments(call)
        call_of = field(addr, "left") or addr
        register = text(field(call_of, "function")).removeprefix("SID_V_")
        if value.type != "binary_expression" or call_of.type != "call_expression":
            continue
        if arguments(call_of)[0].type != "number_literal":
            continue
        op = operator(value)
        if register == "CTRL" and op == "&":
            for side in ("left", "right"):
                yield cell(source(field(value, side), defs))[0], "control_bits", call
        elif (register, op) in (("PW_LO", "<<"), ("PW_HI", ">>")) and text(
            field(value, "right")
        ) == "4":
            name, index = cell(source(field(value, "left"), defs))
            shifts[name, index, text(addr).partition("(")[2]][op] = call
    for (name, *_), parts in shifts.items():
        if len(parts) == 2:
            yield name, "pulse_width_bits", parts["<<"]


class Graph:
    """Collect consumer evidence and propagate it backwards over byte copies."""

    def __init__(self, header, source_text="", arrays=None):
        self.keys = columns(header, arrays)
        self.roles = defaultdict(set)
        self.edges = defaultdict(set)
        self.records = defaultdict(list)
        self.symbols = Storage(header + "\n" + source_text, set()).defs
        self.writers = defaultdict(set)

    def mark(self, name, role, node):
        """Keep every conflicting use for the ambiguity check."""
        if name in self.keys:
            self.roles[self.keys[name]].add((role, line(node)))

    def collect(self, fn):
        """Extract state transfers and direct consumers within a function."""
        defs = copies(fn)
        for init in fn.nodes["init_declarator"]:
            var = text(field(init, "declarator"))
            decls = fn.bindings[var]
            if (
                len(decls) == 1
                and text(field(decls[0], "type")) == "uint16_t"
                and not fn.writes[var]
                and all(n.parent.type != "pointer_expression" for n in fn.ids[var])
            ):
                defs[var] = field(init, "value")
        for name, role, node in (*adjustments(fn, defs), *sid_views(fn, defs)):
            self.mark(name, role, node)
        for value, role in outputs(fn, self.symbols):
            self.mark(cell(source(value, defs))[0], role, value)
        for assign in fn.nodes["assignment_expression"]:
            if operator(assign) == "=":
                self.transfer(assign, defs)

    def transfer(self, assign, defs):
        """Only copy roles through same-index, byte-preserving assignments."""
        left, right = field(assign, "left"), field(assign, "right")
        dst, i = cell(left)
        value = source(right, defs)
        src, j = cell(value)
        if src and i == j:
            if voice(left):
                self.mark(src, voice(left)[0], assign)
            if voice(value):
                if dst in self.keys:
                    self.writers[self.keys[dst]].add(voice(value)[0])
            if src in self.keys and dst in self.keys:
                self.edges[self.keys[dst]].add(self.keys[src])
        if dst in self.keys:
            for call, names, bits in trace(right, defs):
                if not bits:
                    self.records[call].append((dst, names, line(assign)))

    def solve(self):
        """Compute the least fixed point including cycles and multiple writers."""
        queue = deque(self.roles)
        while queue:
            dst = queue.popleft()
            for src in self.edges[dst]:
                extra = self.roles[dst] - self.roles[src]
                if self.roles[dst] and self.writers[dst] - {
                    r for r, _ in self.roles[dst]
                }:
                    extra |= {("conflict", 0)} - self.roles[src]
                if extra:
                    self.roles[src].update(extra)
                    queue.append(src)
        for call, stores in self.records.items():
            evidence = [self.roles[self.keys[name]] for name, _, _ in stores]
            roles = {role for uses in evidence for role, _ in uses}
            for name, _, _ in stores:
                roles.update(self.writers[self.keys[name]])
            if all(evidence) and len(roles) == 1:
                yield call, roles.pop(), stores, sorted(
                    {n for uses in evidence for _, n in uses}
                )


def rewrite(source_text, header, arrays=None):
    """Use aliases so all external storage and index expressions stay unchanged."""
    if not any(map(record_reader, mentioned(source_text))):
        return source_text, header, {"locals": {}, "sites": []}
    graph = Graph(header, source_text, arrays)
    funcs = list(functions(source_text))
    for fn in funcs:
        for key in graph.keys.keys() & fn.bindings.keys():
            del graph.keys[key]
    for fn in funcs:
        graph.collect(fn)
    taken = mentioned(source_text, header)
    helpers = {}
    edits = []
    aliases = {}
    sites = []
    for call, role, stores, consumers in graph.solve():
        reader_role = (
            "saved_" + role
            if role
            in ("frequency_lo", "frequency_hi", "pulse_width_lo", "pulse_width_hi")
            else role
        )
        edits.extend(reader_edits(call, reader_role, helpers, taken))
        for name, _, _ in stores:
            if name not in aliases:
                aliases[name] = unique("saved_" + role, taken)
        sites.append(
            {"line": line(call), "role": role, "stores": stores, "consumers": consumers}
        )
    local = rename_state(funcs, aliases, taken, edits)
    defs = [
        f"#define {name}(base) {reader}((base), {offset})"
        for (reader, offset, _), name in helpers.items()
    ]
    if defs:
        header = extend_header(header, aliases, defs)
    return (
        format_changes(splice(source_text, edits), source_text),
        header,
        {"locals": local, "sites": sites, "aliases": aliases},
    )


def rename_state(funcs, aliases, taken, edits, *, snapshot=False):
    """Give unmodified snapshots the role of the column they read."""
    local = {}
    for fn in funcs:
        occupied = taken.copy()
        mapping = {}
        for name, value in copies(fn).items():
            column, _ = cell(unwrap(value))
            if column in aliases and numbered(name, "v"):
                role = aliases[column]
                mapping[name] = unique(
                    role + "_value" if snapshot else role.removeprefix("saved_"),
                    occupied,
                )
        if mapping:
            local[fn.name] = mapping
        for name, new in (aliases | mapping).items():
            edits.extend((n.start_byte, n.end_byte, new) for n in fn.ids[name])
    return local
