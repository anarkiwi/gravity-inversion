"""Infer per-read field roles from immutable copies and hardware consumers."""

from collections import defaultdict
from sidlifter.csyntax import defines, integer, names as mentioned, numbered
from sidlifter.recovery.index_flow import operator, halves
from sidlifter.recovery.indirect import functions
from sidlifter.recovery.layout_rewrite import extend_header, format_changes, unique
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import record_reader, stream_position
from sidlifter.recovery.traversal import arguments, field, line, text

VOICE = (
    "frequency_lo",
    "frequency_hi",
    "pulse_width_lo",
    "pulse_width_hi",
    "control",
    "attack_decay",
    "sustain_release",
)
FILTER = ("cutoff_lo", "cutoff_hi", "resonance_routing", "mode_volume")


def voice(node):
    """Resolve a prior typed voice view with its exact indexing expression."""
    if node.type == "subscript_expression":
        role = text(field(node, "argument")).removeprefix("voice_")
        if role in VOICE and text(field(node, "argument")).startswith("voice_"):
            return role, text(field(node, "index"))
    return None


def sid(addr, symbols):
    """Decode fixed SID destinations and candidate voice-relative writes."""
    index = ""
    if addr.type == "binary_expression" and operator(addr) == "+":
        index = text(field(addr, "right"))
        addr = field(addr, "left")
    token = text(addr)
    value = integer(symbols.get(token, token))
    if value is None:
        return None
    offset = value - 0xD400
    if 0 <= offset < 21 and (not index or offset < 7):
        return VOICE[offset % 7], index
    if not index and 21 <= offset <= 24:
        return FILTER[offset - 21], index
    return None


def outputs(fn, symbols):
    """Require a matching named register transfer for a dynamic lane."""
    writes = []
    lanes = set()
    for call in fn.nodes["call_expression"]:
        if text(field(call, "function")) != "io_write" or len(arguments(call)) != 2:
            continue
        addr, value = arguments(call)
        target = sid(addr, symbols)
        if target:
            role, index = target
            if index and voice(value) == target:
                lanes.add(index)
            writes.append((value, role, index))
    for value, role, index in writes:
        if not index or index in lanes:
            yield value, role


def sinks(fn, symbols):
    """Map direct consumers to record roles, retaining partial-bit evidence."""
    for node, role in outputs(fn, symbols):
        yield node, role
    for assignment in fn.nodes["assignment_expression"]:
        if operator(assignment) != "=":
            continue
        left = field(assignment, "left")
        target = voice(left)
        if target:
            yield field(assignment, "right"), target[0]
        if left.type == "subscript_expression":
            name = text(field(left, "argument"))
            if stream_position(name):
                yield field(assignment, "right"), name.replace("_pos", "_position")
    for add in fn.nodes["binary_expression"]:
        if operator(add) != "+":
            continue
        for side in ("left", "right"):
            expr = unwrap(field(add, side))
            pair = halves(expr)
            if pair and operator(expr) == "|":
                yield pair[0], "addend_lo"
                high = unwrap(pair[1])
                if (
                    high.type == "cast_expression"
                    and text(field(high, "type")) == "uint16_t"
                ):
                    yield field(high, "value"), "addend_hi"
    for switch in fn.nodes["switch_statement"]:
        yield field(switch, "condition"), "command_tag"


def unwrap(node):
    """Only remove grouping, never implicit changes of byte width."""
    while node.type == "parenthesized_expression":
        node = node.named_children[0]
    return node


def copies(fn):
    """Only follow initialized byte bindings with no later writes or escape."""
    return {
        text(field(n, "declarator")): field(n, "value")
        for n in fn.nodes["init_declarator"]
        if fn.unique_byte(text(field(n, "declarator")))
        and not fn.writes[text(field(n, "declarator"))]
    }


def trace(node, bindings, seen=(), bits=False):
    """Follow an unmodified byte or a component of a bitwise expression."""
    node = unwrap(node)
    name = text(node)
    if node.type == "identifier" and name in bindings and name not in seen:
        origin = bindings[name]
        if origin.end_byte <= node.start_byte:
            yield from trace(origin, bindings, seen + (name,), bits)
    elif node.type == "binary_expression" and operator(node) in ("&", "|"):
        for side in ("left", "right"):
            yield from trace(field(node, side), bindings, seen, True)
    elif node.type == "call_expression" and record_reader(
        text(field(node, "function"))
    ):
        args = arguments(node)
        if len(args) == 2 and integer(text(args[1])) is not None:
            yield node, seen, bits


def infer(fn, symbols):
    """Merge consistent uses of one read without merging command variants."""
    evidence = defaultdict(list)
    bindings = copies(fn)
    for sink, role in sinks(fn, symbols):
        for call, names, bits in trace(sink, bindings):
            evidence[call].append((role, bits, names, line(sink)))
    for call, uses in sorted(evidence.items(), key=lambda item: item[0].start_byte):
        roles = {u[0] for u in uses}
        if len(roles) == 1:
            role = roles.pop()
            if all(u[1] for u in uses):
                role += "_bits"
            yield call, role, uses


def rewrite(source, header):
    """Keep reader expansion and variable references intact across scopes."""
    symbols = defines(header, source)
    taken = mentioned(source, header)
    helpers = {}
    edits = []
    local = {}
    sites = []
    for fn in functions(source):
        mapping = {}
        occupied = taken.copy()
        for call, role, uses in infer(fn, symbols):
            edits.extend(reader_edits(call, role, helpers, taken))
            sites.append(
                {
                    "function": fn.name,
                    "line": line(call),
                    "offset": text(arguments(call)[1]),
                    "role": role,
                    "consumers": sorted({u[3] for u in uses}),
                }
            )
            for _, _, names, _ in uses:
                for name in reversed(names):
                    if name not in mapping and numbered(name, "v"):
                        mapping[name] = unique(role, occupied)
        if mapping:
            local[fn.name] = mapping
            for old, new in mapping.items():
                edits.extend((n.start_byte, n.end_byte, new) for n in fn.ids[old])
    defs = [
        f"#define {name}(base) {reader}((base), {offset})"
        for (reader, offset, _), name in helpers.items()
    ]
    if defs:
        header = extend_header(header, {}, defs)
    return (
        format_changes(splice(source, edits), source),
        header,
        {"locals": local, "sites": sites},
    )


def reader_edits(call, role, helpers, taken):
    """Keep the base expression available for independent scoped edits."""
    reader = field(call, "function")
    base, offset = arguments(call)
    key = text(reader), text(offset), role
    if key not in helpers:
        helpers[key] = unique("read_" + role, taken)
    yield reader.start_byte, reader.end_byte, helpers[key]
    yield base.end_byte, offset.end_byte, ""
