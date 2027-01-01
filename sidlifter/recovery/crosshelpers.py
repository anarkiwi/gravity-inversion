"""Find lane-indexed table positions advanced by a directly called helper."""

from collections import defaultdict


from sidlifter.recovery.traversal import field, walk


def _cell(node):
    if node.type != "subscript_expression":
        return None
    base, lane = field(node, "argument"), field(node, "index")
    if base.type == lane.type == "identifier":
        return base.text, lane.text
    return None


def _stable(body):
    """Collect unmodified formal lanes and immutable automatic initializers."""
    params = field(field(body.parent, "declarator"), "parameters")
    lanes = {
        d.text: i
        for i, p in enumerate(params.named_children)
        if (d := field(p, "declarator")) and d.type == "identifier"
    }
    locals_ = {}
    changed = set()
    for node in walk(body):
        if node.type == "init_declarator":
            name = field(node, "declarator").text
            if name in locals_ or name in lanes:
                changed.add(name)
            locals_[name] = field(node, "value")
        if node.type in (
            "update_expression",
            "assignment_expression",
            "pointer_expression",
        ):
            dest = field(node, "left") or field(node, "argument")
            if dest and dest.type == "identifier":
                changed.add(dest.text)
    return (
        {k: v for k, v in lanes.items() if k not in changed},
        {k: v for k, v in locals_.items() if k not in changed},
    )


def _step(expr, cell, copies):
    if expr.type == "update_expression":
        return 1 if field(expr, "operator").text == b"++" else -1
    op = field(expr, "operator").text
    rhs = field(expr, "right")
    if op == b"=":
        if rhs.text == b"0":
            return 0
        if rhs.type != "binary_expression":
            return None
        left = field(rhs, "left")
        if left.type == "identifier" and left.text in copies:
            left = copies[left.text]
            if left.parent.parent.next_named_sibling != expr.parent:
                return None
        if _cell(left) != cell:
            return None
        op = field(rhs, "operator").text
        rhs = field(rhs, "right")
    elif op in (b"+=", b"-="):
        op = op[:1]

    return _stride(op, rhs)


def _stride(op, rhs):
    if op in (b"+", b"-") and rhs.type == "number_literal":
        try:
            amount = int(rhs.text, 0)
        except ValueError:
            return None
        if amount:
            return amount if op == b"+" else -amount
    return None


def _stores(body, lanes, copies):
    """Summarize direct straight-line writes before branching."""
    for stmt in body.named_children:
        if stmt.type in ("comment", "declaration"):
            continue
        if stmt.type != "expression_statement":
            break
        if not stmt.named_children:
            continue
        expr = stmt.named_children[0]
        if expr.type not in ("assignment_expression", "update_expression"):
            break
        cell = _cell(field(expr, "left") or field(expr, "argument"))
        if cell and cell[1] in lanes:
            stride = _step(expr, cell, copies)
            if stride is not None:
                yield cell[0], lanes[cell[1]], stmt.start_point.row + 1, stride


def _sources(node, copies):
    """Look through address arithmetic, stopping at each loaded value."""
    if node.type == "identifier" and node.text in copies:
        yield from _sources(copies[node.text], {})
    elif node.type == "subscript_expression":
        if cell := _cell(node):
            yield cell, node
    elif node.type in (
        "cast_expression",
        "binary_expression",
        "parenthesized_expression",
    ):
        for child in node.named_children:
            yield from _sources(child, copies)


def _effects(call, stores, seen):
    callee = field(call, "function").text
    args = field(call, "arguments").named_children
    for base, index, line, stride in stores.get(callee, ()):
        if index < len(args):
            cell = base, args[index].text
            if cell in seen:
                yield cell, {
                    "function": callee.decode(),
                    "line": line,
                    "stride": stride,
                }


def _caller(name, body, lanes, copies, stores):
    seen = {}
    grouped = defaultdict(list)
    for node in walk(body):
        if node.type in ("assignment_expression", "update_expression"):
            seen.pop(_cell(field(node, "left") or field(node, "argument")), None)
        if node.type == "subscript_expression":
            if node.parent.type == "assignment_expression" and node == field(
                node.parent, "left"
            ):
                continue
            for cell, source in _sources(field(node, "index"), copies):
                if cell[1] in lanes:
                    seen[cell] = (source.text.decode(), node.start_point.row + 1)
        if node.type == "call_expression":
            effects = list(_effects(node, stores, seen))
            resets = [
                {"cell": seen[key][0], "line": effect["line"]}
                for key, effect in effects
                if not effect["stride"]
            ]
            for key, effect in effects:
                if effect["stride"]:
                    grouped[seen[key]].append(
                        {**effect, "call": node.start_point.row + 1, "resets": resets}
                    )
    for (cell, line), helpers in grouped.items():
        yield {
            "function": name.decode(),
            "cell": cell,
            "line": line,
            "helpers": helpers,
        }


def analyze(root):
    """Return lexical lookup and call witnesses, without asserting feasibility."""
    functions = {}
    for fn in root.named_children:
        if fn.type == "function_definition":
            body = field(fn, "body")
            name = field(field(fn, "declarator"), "declarator")
            if name and name.type == "identifier":
                functions[name.text] = (body, *_stable(body))
    stores = {name: list(_stores(*args)) for name, args in functions.items()}
    return [
        row for name, args in functions.items() for row in _caller(name, *args, stores)
    ]
