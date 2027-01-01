"""Recognize countdown recurrences and compare-and-copy modulation endpoints."""

from collections import defaultdict
from sidlifter.csyntax import names as mentioned
from sidlifter.recovery.indirect import functions
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.layout_rewrite import extend_header, format_changes, unique
from sidlifter.recovery.record_fields import copies, reader_edits, trace, unwrap
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import ADJUSTED, WORDS
from sidlifter.recovery.state_fields import rename_state, cell, columns, source
from sidlifter.recovery.traversal import field, line, text, walk


def assignments(root):
    """Plain stores only."""
    for node in walk(root):
        if node.type == "assignment_expression" and operator(node) == "=":
            yield node


def tick(store, defs, fn):
    """Require a unit decrement of an immutable snapshot of this same row."""
    expr = unwrap(field(store, "right"))
    if (
        expr.type != "binary_expression"
        or operator(expr) != "-"
        or text(field(expr, "right")) != "1"
    ):
        return None
    old = text(field(expr, "left"))
    dst = field(store, "left")
    if old not in defs or text(unwrap(defs[old])) != text(dst):
        return None
    name, row = cell(dst)
    if not name or not row.isidentifier():
        return None
    if any(
        defs[old].end_byte < n.start_byte < store.start_byte
        for key in (row, text(dst))
        for n in fn.writes[key]
    ):
        return None
    return name, row, old


#: The limit a byte of a voice's word is compared with, by the byte's name.
LIMITS = {
    f"voice_{word}_{half}": f"{word}_limit_{half}"
    for word in WORDS
    for half in ("lo", "hi")
}


def expiry(store, old):
    """Find an old-value terminal test in the same straight-line block."""
    stmt = store.parent
    if stmt.type != "expression_statement":
        return None
    node = stmt.next_named_sibling
    while node:
        if node.type == "if_statement":
            condition = unwrap(field(node, "condition"))
            if condition.type == "binary_expression":
                op = operator(condition)
                left, right = text(field(condition, "left")), text(
                    field(condition, "right")
                )
                if op in ("==", "!=") and (left, right) in ((old, "1"), ("1", old)):
                    return node, op
                if (
                    op == "<="
                    and right == "-1"
                    and "".join(left.split()) == f"(int8_t)({old}-1)"
                ):
                    return node, "signed"
            if not text(condition).startswith("codechk(") or any(
                assignments(field(node, "consequence"))
            ):
                break
        elif node.type != "expression_statement" or any(
            text(field(a, "left")) == text(field(store, "left"))
            for a in assignments(node)
        ):
            break
        node = node.next_named_sibling
    return None


def following(node):
    """Collect the uninterrupted assignment sequence following a guard."""
    node = node.next_named_sibling
    while node and node.type in ("expression_statement", "labeled_statement"):
        if node.type == "labeled_statement" and not text(node).endswith(":;"):
            break
        yield from assignments(node)
        node = node.next_named_sibling


def modulation(branch, row, defs):
    """Find same-lane voice adjustments made while a countdown is active."""
    if not branch:
        return
    for store in assignments(branch):
        left = field(store, "left")
        name, index = cell(left)
        expr = source(field(store, "right"), defs)
        if (
            name not in ADJUSTED
            or index != row
            or expr.type != "binary_expression"
            or operator(expr) not in ("+", "-")
        ):
            continue
        if text(source(field(expr, "left"), defs)) != text(left):
            continue
        step, lane = cell(source(field(expr, "right"), defs))
        if step and lane == row:
            yield ADJUSTED[name], step, store, operator(expr)


def reloads(guard, op, timer, row, defs):
    """Follow an expiry arm or fall-through after the active arm."""
    if op == "signed":
        return
    if op == "==":
        stores = assignments(field(guard, "consequence"))
    elif field(guard, "alternative"):
        stores = assignments(field(guard, "alternative"))
    elif any(
        n.type
        in (
            "return_statement",
            "goto_statement",
            "continue_statement",
            "break_statement",
        )
        for n in walk(field(guard, "consequence"))
    ):
        stores = following(guard)
    else:
        return
    for store in stores:
        if cell(field(store, "left")) != (timer, row):
            continue
        value = source(field(store, "right"), defs)
        masked = value.type == "binary_expression" and operator(value) == "&"
        if masked:
            value = source(field(value, "left"), defs)
        name, index = cell(value)
        if name and name != timer and index == row:
            yield name, "reload_bits" if masked else "reload", store
        break


def limits(fn, defs):
    """Require a comparison and a copy into the exact same voice lane."""
    for guard in fn.nodes["if_statement"]:
        body = field(guard, "consequence")
        stores = list(assignments(body))
        if body.type == "return_statement" or any(
            n.type == "return_statement" for n in body.named_children
        ):
            stores.extend(following(guard))
        for cmp in walk(field(guard, "condition")):
            if cmp.type != "binary_expression" or operator(cmp) not in (
                ">",
                ">=",
                "<",
                "<=",
            ):
                continue
            pair = {text(source(field(cmp, side), defs)) for side in ("left", "right")}
            for store in stores:
                left = field(store, "left")
                right = source(field(store, "right"), defs)
                target, row = cell(left)
                bound, index = cell(right)
                if (
                    target in LIMITS
                    and bound
                    and index == row
                    and {text(left), text(right)} == pair
                ):
                    yield bound, LIMITS[target], store


def events(fn, defs):
    """Keep related evidence together for each countdown."""
    for store in fn.nodes["assignment_expression"]:
        info = tick(store, defs, fn) if operator(store) == "=" else None
        if not info:
            continue
        timer, row, old = info
        check = expiry(store, old)
        if not check:
            continue
        guard, op = check
        yield timer, timer, "countdown", store
        active = field(guard, "consequence" if op == "!=" else "alternative")
        for stem, name, node, sign in modulation(active, row, defs):
            yield timer, name, stem + "_step" + sign, node
        for name, role, node in reloads(guard, op, timer, row, defs):
            yield timer, name, role, node


def roles(funcs, keys):
    """Resolve evidence by physical column and reject contradictory uses."""
    evidence = defaultdict(set)
    domains = defaultdict(set)
    hits = []
    directions = defaultdict(set)
    for fn in funcs:
        defs = copies(fn)
        for timer, name, role, node in events(fn, defs):
            if timer in keys and name in keys:
                hits.append((timer, name, role, line(node)))
                if role.endswith(("+", "-")):
                    directions[keys[name]].add(role[-1])
                    domains[keys[timer]].add(role[:-1].removesuffix("_step"))
        for name, role, node in limits(fn, defs):
            if name in keys:
                evidence[keys[name]].add((role, line(node)))
    for timer, name, role, where in hits:
        stems = domains[keys[timer]]
        if role.endswith(("+", "-")):
            suffix = "_step"
            if len(directions[keys[name]]) == 1:
                suffix = "_rise_step" if role.endswith("+") else "_fall_step"
            role = role[:-1].removesuffix("_step") + suffix
        if role.endswith("_step") or not stems:
            evidence[keys[name]].add((role, where))
        elif len(stems) == 1:
            evidence[keys[name]].add((next(iter(stems)) + "_" + role, where))
    return {
        name: next(iter(evidence[key]))[0]
        for name, key in keys.items()
        if len({r for r, _ in evidence[key]}) == 1
    }, evidence


def fields(funcs, names):
    """Use only unambiguous full-byte record stores."""
    uses = defaultdict(set)
    for fn in funcs:
        defs = copies(fn)
        for store in fn.nodes["assignment_expression"]:
            dst, _ = cell(field(store, "left"))
            if not dst or operator(store) != "=":
                continue
            for call, _, bits in trace(field(store, "right"), defs):
                if not bits:
                    uses[call].add(names.get(dst))
    for call, targets in uses.items():
        if len(targets) == 1 and None not in targets:
            yield call, targets.pop()


def rewrite(source_text, header, arrays=None):
    """Emit private aliases and keep the original lvalues and field offsets."""
    funcs = list(functions(source_text))
    keys = columns(header, arrays)
    for fn in funcs:
        for key in keys.keys() & fn.bindings.keys():
            del keys[key]
    names, evidence = roles(funcs, keys)
    taken = mentioned(source_text, header)
    aliases = {key: unique(name, taken) for key, name in sorted(names.items())}
    edits = []
    helpers = {}
    sites = []
    for call, role in fields(funcs, names):
        edits.extend(reader_edits(call, role, helpers, taken))
        sites.append((line(call), role))
    local = rename_state(funcs, aliases, taken, edits, snapshot=True)
    defs = [
        f"#define {name}(base) {reader}((base), {offset})"
        for (reader, offset, _), name in helpers.items()
    ]
    if aliases:
        header = extend_header(header, aliases, defs)
    return (
        format_changes(splice(source_text, edits), source_text),
        header,
        {
            "locals": local,
            "aliases": aliases,
            "sites": sites,
            "evidence": {k: sorted(evidence[keys[k]]) for k in names},
        },
    )
