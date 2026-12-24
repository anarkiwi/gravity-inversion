"""Name persistent C dispatch values from the operations in selected handlers."""

import re
from collections import Counter, defaultdict
from recovery.indirect import functions
from recovery.index_flow import operator
from recovery.layout_rewrite import extend_header, format_changes, unique
from recovery.layout_types import DEFINE
from recovery.record_fields import copies, outputs, reader_edits, unwrap, sid
from recovery.share_records import splice
from recovery.state_fields import rename_state, source, cell, columns
from recovery.timers import fields
from recovery.traversal import arguments, field, line, text, walk


def literal(node):
    """Restrict tokens to plain byte constants."""
    token = text(node)
    if re.fullmatch(r"0[xX][\da-fA-F]+|0|[1-9]\d*", token) and int(token, 0) < 256:
        return int(token, 0)
    return None


def registers(funcs, symbols):
    """Identify scalar SID state with one register destination."""
    roles = defaultdict(set)
    for fn in funcs:
        for value, role in outputs(fn, symbols):
            expr = unwrap(value)
            parts = [expr]
            if expr.type == "binary_expression" and operator(expr) == "|":
                parts = [field(expr, side) for side in ("left", "right")]
            for part in parts:
                if re.fullmatch(r"state_\w+", text(part)):
                    roles[text(part)].add(role)
    return {
        name: next(iter(values)) for name, values in roles.items() if len(values) == 1
    }


def effect(store, defs, register):
    """Identify an in-place addition or subtraction of a register value."""
    left = field(store, "left")
    name, _ = cell(left)
    match = re.fullmatch(r"(?:voice|saved)_(frequency|pulse_width)_(?:lo|bits)", name)
    domain = match[1] if match else register.get(text(left))
    if not domain or operator(store) != "=":
        return None
    expr = source(field(store, "right"), defs)
    if expr.type != "binary_expression" or operator(expr) not in ("+", "-"):
        return None
    a, b = (text(source(field(expr, side), defs)) for side in ("left", "right"))
    if a == text(left) or (operator(expr) == "+" and b == text(left)):
        return domain, "add" if operator(expr) == "+" else "subtract"
    return None


def actions(nodes, defs, register, handlers):
    """Combine direct actions and single-level handler summaries."""
    result = set()
    for root in nodes:
        for n in walk(root):
            if n.type == "assignment_expression":
                op = effect(n, defs, register)
                if op:
                    result.add(op)
            elif n.type == "call_expression":
                result.update(handlers.get(text(field(n, "function")), ()))
    return result


def timer_action(case, defs):
    """Identify a countdown tick and any gate clearing in that arm."""
    counters = set()
    clears = False
    for n in walk(case):
        if n.type == "assignment_expression" and operator(n) == "=":
            left = field(n, "left")
            name, _ = cell(left)
            rhs = field(n, "right")
            if (
                re.fullmatch(r"countdown(?:_\d+)?", name)
                and rhs.type == "binary_expression"
                and operator(rhs) == "-"
                and literal(field(rhs, "right")) == 1
                and text(source(field(rhs, "left"), defs)) == text(left)
            ):
                counters.add(name)
        if (
            n.type == "call_expression"
            and text(field(n, "function")) == "io_write"
            and len(arguments(n)) == 2
        ):
            addr, value = arguments(n)
            dest = sid(addr, {})
            if (
                dest
                and dest[0] == "control"
                and value.type == "binary_expression"
                and operator(value) == "&"
                and literal(field(value, "right")) == 254
            ):
                clears = True
    if len(counters) == 1:
        return {("timer", counters.pop() + ("_gate_off" if clears else ""))}
    return set()


def terminal(node):
    """Only accept an unconditional final statement in a block."""
    while node.type == "compound_statement" and node.named_children:
        node = node.named_children[-1]
    return node.type


def dispatch(node, defs, register, handlers):
    """Accept a single action domain and direct, non-fallthrough cases."""
    cases = {}
    tokens = []
    domains = set()
    for case in field(node, "body").named_children:
        if case.type != "case_statement":
            continue
        value = field(case, "value")
        key = literal(value)
        body = [n for n in case.named_children if n != value]
        if (value and key is None) or not body:
            return None
        if case.next_named_sibling and terminal(body[-1]) not in (
            "break_statement",
            "return_statement",
            "goto_statement",
            "continue_statement",
        ):
            return None
        if value:
            tokens.append((key, value))
        ops = actions(body, defs, register, handlers) | timer_action(case, defs)
        if len(ops) > 1:
            return None
        if ops:
            domain, role = ops.pop()
            domains.add(domain)
            cases[key] = role
        elif re.fullmatch(r"\s*\{?\s*break;\s*\}?\s*", " ".join(map(text, body))):
            cases[key] = "idle"
        else:
            cases[key] = None
    if len(domains) != 1 or len(set(cases.values()) - {None}) < 2:
        return None
    return domains.pop(), cases, tokens


def masked_arm(guard, defs):
    """Identify a single tested bit of an immutable byte snapshot."""
    cond = unwrap(field(guard, "condition"))
    if (
        cond.type != "binary_expression"
        or operator(cond) != "!="
        or text(field(cond, "right")) != "0"
    ):
        return None
    mask = unwrap(field(cond, "left"))
    if mask.type != "binary_expression" or operator(mask) != "&":
        return None
    token = field(mask, "right")
    bit = literal(token)
    variable = field(mask, "left")
    if not bit or bit >= 128 or bit & (bit - 1) or text(variable) not in defs:
        return None
    return variable, token, bit


def flags(fn, defs, register, handlers):
    """Match a masked arm and a high-bit early exit for an unsigned byte."""
    for guard in fn.nodes["if_statement"]:
        mask_info = masked_arm(guard, defs)
        if not mask_info:
            continue
        variable, token, bit = mask_info
        split = flag_branches(guard, variable)
        if not split:
            continue
        arm, rest, threshold = split
        first = actions([arm], defs, register, handlers)
        second = actions(rest, defs, register, handlers)
        if len(first) == len(second) == 1:
            domain, one = first.pop()
            target, two = second.pop()
            if domain == target and one != two:
                name, _ = cell(source(variable, defs))
                yield name, domain, {bit: one + "_flag", 128: two + "_flag"}, [
                    (bit, token)
                ] + threshold


def observations(fn, defs):
    """Gather constant transitions and comparisons without rewriting arithmetic."""
    for kind in ("assignment_expression", "binary_expression"):
        for node in fn.nodes[kind]:
            if operator(node) not in ("=", "==", "!="):
                continue
            left = field(node, "left")
            right = field(node, "right")
            if kind == "binary_expression":
                if literal(left) is not None:
                    left, right = right, left
                left = source(left, defs)
            name, _ = cell(left)
            if name and literal(right) is not None:
                yield name, right, kind == "assignment_expression"


def plans(funcs, keys, register):
    """Keep only selectors with persistent writes and one dispatch grammar."""
    handlers = {fn.name: actions([fn.body], copies(fn), register, {}) for fn in funcs}
    candidates = defaultdict(list)
    uses = defaultdict(list)
    writes = defaultdict(set)
    for fn in funcs:
        defs = copies(fn)
        for name, node, store in observations(fn, defs):
            if name in keys:
                uses[name].append((literal(node), node))
                if store:
                    writes[name].add(literal(node))
        for node in fn.nodes["switch_statement"]:
            name, _ = cell(source(field(node, "condition"), defs))
            if name in keys:
                candidates[name].append(dispatch(node, defs, register, handlers))
        for name, domain, values, tokens in flags(fn, defs, register, handlers):
            if name in keys:
                candidates[name].append((domain, values, tokens))
    for name, specs in candidates.items():
        if len(specs) != 1 or not specs[0] or not writes[name]:
            continue
        domain, values, tokens = specs[0]
        if not any(values.get(v, values.get(None)) for v in writes[name]):
            continue
        tokens.extend((v, n) for v, n in uses[name] if v in values or v in writes[name])
        if len({(v, text(n)) for v, n in tokens}) == len({v for v, _ in tokens}):
            yield name, domain, values, tokens


def rewrite(source_text, header):
    """Preserve branch expressions, ABI and literal types with private macros."""
    funcs = list(functions(source_text))
    keys = columns(header)
    counts = Counter(keys.values())
    keys = {name: key for name, key in keys.items() if counts[key] == 1}
    for fn in funcs:
        for name in keys.keys() & fn.bindings.keys():
            del keys[name]
    register = registers(funcs, dict(DEFINE.findall(header + "\n" + source_text)))
    taken = set(re.findall(r"\b\w+\b", source_text + "\n" + header))
    aliases, defs, edits, states = labels(funcs, keys, register, taken)
    local = rename_state(funcs, aliases, taken, edits, snapshot=True)
    helpers = {}
    sites = []
    for call, role in fields(funcs, aliases):
        edits.extend(reader_edits(call, role, helpers, taken))
        sites.append((line(call), role))
    defs.extend(
        f"#define {name}(base) {reader}((base), {offset})"
        for (reader, offset, _), name in helpers.items()
    )
    header = extend_header(header, aliases, defs) if defs else header
    return (
        format_changes(splice(source_text, edits), source_text),
        header,
        {"locals": local, "aliases": aliases, "states": states, "sites": sites},
    )


def labels(funcs, keys, register, taken):
    """Name explicit transitions, comparisons and matching dispatch arms."""
    aliases = {}
    defs = []
    edits = []
    states = {}
    for name, domain, values, tokens in plans(funcs, keys, register):
        aliases[name] = unique(
            domain + ("_update" if domain == "mode_volume" else "_mode"), taken
        )
        constants = {}
        for number, node in tokens:
            action = values.get(number, values.get(None))
            if not action:
                continue
            if number not in constants:
                label = unique((domain + "_" + action).upper(), taken)
                constants[number] = label
                defs.append(f"#define {label} {text(node)}")
            edits.append((node.start_byte, node.end_byte, constants[number]))
        states[name] = constants
    return aliases, defs, edits, states


def flag_branches(guard, variable):
    """Require opposite branches on a mask and the high bit of the same byte."""
    other = guard.next_named_sibling
    if (
        not other
        or other.type != "if_statement"
        or field(guard, "alternative")
        or field(other, "alternative")
    ):
        return None
    test = unwrap(field(other, "condition"))
    if test.type != "binary_expression" or text(field(test, "left")) != text(variable):
        return None
    op = operator(test)
    high = field(test, "right")
    if (op, literal(high)) not in (("<", 128), ("<=", 127)):
        return None
    arm = field(guard, "consequence")
    if terminal(arm) != "return_statement" or not re.fullmatch(
        r"\{?\s*return;\s*\}?", text(field(other, "consequence"))
    ):
        return None
    rest = [n for n in other.parent.named_children if n.start_byte >= other.end_byte]
    return arm, rest, ([(128, high)] if op == "<" else [])
