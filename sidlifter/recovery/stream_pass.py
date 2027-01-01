"""Recover stream transfers and rewrite byte cursors in frozen generated C."""

import string

from sidlifter.csyntax import names, rename, state_array
from sidlifter.recovery import crosshelpers
from sidlifter.recovery.commandloop import project
from sidlifter.recovery.shared_steps import edits as shared_edits
from sidlifter.recovery.traversal import field, guards, line, offset, parse, text


def _advance(states, event):
    if "redirect" in event:
        return {(event["redirect"], 0)}
    if "summary" in event:
        helper = event["summary"]
        nested = alternatives(helper["updates"], helper["return_stride"])
        if nested is None:
            return None
        steps = nested["start"]
    else:
        steps = [event["stride"]]
    return {(base, (n + step) % 256) for base, n in states for step in steps}


def _flow(events, states, depth):
    """Fork at each conditional and union its mutually exclusive exits."""
    i = 0
    while i < len(events) and states is not None:
        event = events[i]
        if depth == len(event["branches"]):
            states = _advance(states, event)
            i += 1
            continue
        key = event["branches"][depth][0]
        arms = ([], [])
        while i < len(events):
            path = events[i]["branches"]
            if depth >= len(path) or path[depth][0] != key:
                break
            arms[path[depth][1]].append(events[i])
            i += 1
        left, right = (_flow(arm, states, depth + 1) for arm in arms)
        states = None if left is None or right is None else left | right
    return states


def alternatives(events, final):
    """Compose guarded byte updates, separating stream-relative redirects."""
    if any(g.startswith(("loop@", "case ")) for e in events for g in e["guards"]):
        return None
    states = _flow(events, {("start", 0)}, 0)
    if states is None:
        return None
    return {
        base: sorted({(n + final) % 256 for origin, n in states if origin == base})
        for base in sorted({origin for origin, _ in states})
    }


def roles(report):
    """Assign the same storage role in caller and callee."""
    for row in report["streams"]:
        yield row["cell"], "stream_pos"
    for row in report["rings"]:
        yield row["cell"], "phase_index"
    for row in report["shared"]:
        yield row["cell"], "stream_pos"
        for helper in row["helpers"]:
            for reset in helper["resets"]:
                yield reset["cell"], "nested_pos"


def positions(report):
    """Return local bindings of positions and decoder parameters."""
    for row in report["streams"]:
        yield row["function"], row["position"]
        for event in row["updates"]:
            if "summary" in event:
                yield event["callee"], event["summary"]["parameter"]


def local_edits(fn, var):
    """Keep the original promotions in every lookup and writeback."""
    name = "cursor"
    if name in fn.ids or not fn.unique_byte(var):
        return
    decl = fn.bindings[var][0]
    if decl.type == "declaration" and decl.parent != fn.body:
        return
    folded = set()
    for node in fn.writes[var]:
        if node.type != "assignment_expression" or text(field(node, "operator")) != "=":
            continue
        step = offset(field(node, "right"), var)
        if not step or node.parent.type != "expression_statement" or b"/" in node.text:
            continue
        folded.update((field(node, "left"), field(field(node, "right"), "left")))
        op = "+" if step > 0 else "-"
        replacement = op * 2 + name if abs(step) == 1 else f"{name} {op}= {abs(step)}"
        yield node.start_byte, node.end_byte, replacement.encode()
    for node in fn.ids[var]:
        if node not in folded:
            yield node.start_byte, node.end_byte, name.encode()


def rewrite(source, header, funcs, report, arrays=None):
    """Rename only generated array macros and unique local byte positions."""
    edits = list(set(shared_edits(funcs, report, header)))
    bindings = {}
    for fn, var in positions(report):
        bindings.setdefault(fn, set()).add(var)
    for fn, variables in bindings.items():
        if len(variables) == 1 and b"cursor" not in header:
            edits.extend(local_edits(funcs[fn], next(iter(variables))))
    boundary = len(source)
    for start, end, update in sorted(edits, reverse=True):
        if end > boundary:
            raise ValueError("overlapping cursor edits")
        boundary = start
        source = source[:start] + update + source[end:]
    for cell, role in sorted(set(roles(report))):
        key = cell.split("[")[0]
        if not state_array(key, arrays):
            continue
        name = f"{role}_{key[len(key.rstrip(string.digits)):]}"
        if b"#define %s " % key.encode() in header and name not in names(
            source, header
        ):
            source, header = (rename(code, {key: name}) for code in (source, header))
    return source, header


def analyze(source, header, arrays=None):
    """Return witness records and a readable source pair."""
    root, functions = parse(source)
    report = {
        "streams": [s for f in functions.values() for s in f.streams(functions)],
        "rings": [s for f in functions.values() for s in f.rings()],
        "shared": crosshelpers.analyze(root),
    }
    for row in report["streams"]:
        row["offsets"] = alternatives(row["updates"], row["final_stride"])
        if row["offsets"] is None:
            row["loop"] = project(functions[row["function"]], row)
    for row in report["shared"]:
        fn = functions.get(row["function"])
        if fn:
            for helper in row["helpers"]:
                helper["guards"] = [
                    guards(c, fn.body)
                    for c in fn.nodes["call_expression"]
                    if line(c) == helper["call"]
                    and text(field(c, "function")) == helper["function"]
                ]
    return report, rewrite(source, header, functions, report, arrays)
