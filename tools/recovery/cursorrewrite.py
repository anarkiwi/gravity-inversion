# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Opt-in C reductions grounded in cursor inventory and local liveness."""

from pycparser import c_ast as c

from wayward_eagle.c import query as q
from wayward_eagle.cursors import source_span as _span, source_text, _constant
from recovery import wordstep
from recovery.inventory import inventory


def _plain(unit, node):
    return all(
        not loc.macro and loc.file == unit.path
        for x in q.walk(node, q.TYPES)
        for loc in unit.range(x)
    )


def _byte(unit, node):
    return node in unit.sema and unit.sema[node].type.canon == "unsigned char"


def _step(unit, node, sites):
    if not isinstance(node, c.Assignment) or node.op != "=":
        return None
    cell, rhs = node.lvalue, node.rvalue
    if not (
        _byte(unit, cell)
        and isinstance(rhs, c.BinaryOp)
        and rhs.op in ("+", "-")
        and isinstance(rhs.right, c.Constant)
        and rhs.right.value == "1"
        and _plain(unit, node)
    ):
        return None
    if isinstance(cell, c.ArrayRef):
        if not (
            isinstance(cell.name, c.ID)
            and "volatile" not in unit.sema[cell.name].type.canon
            and isinstance(cell.subscript, (c.ID, c.Constant))
            and "volatile" not in unit.sema[cell.subscript].type.canon
        ):
            return None
    elif not isinstance(cell, c.ID):
        return None
    name = source_text(unit, cell)
    if (unit.line(node), name) not in sites:
        return None
    return name, rhs.op * 2


def _advance(graph, previous, node, step):
    unit = graph.unit
    name, op = step
    left = node.rvalue.left
    end = _span(unit, node)[1]
    if unit.text[end : end + 1] != b";":
        return None
    if q.key(left, unit, converted=False) == q.key(node.lvalue, unit, converted=False):
        return _span(unit, node)[0], end, (op + name).encode()
    if not (
        isinstance(previous, c.Decl)
        and previous.init
        and not previous.storage
        and _byte(unit, previous)
        and isinstance(left, c.ID)
    ):
        return None
    if (
        unit.sema[left].ref == unit.sema[previous].ref
        and unit.sema[left].ref in graph.own
        and q.key(previous.init, unit, converted=False)
        == q.key(node.lvalue, unit, converted=False)
        and _plain(unit, previous)
    ):
        start, stop = _span(unit, previous.init)
        if unit.text[stop : _span(unit, node)[0]].strip() == b";":
            return start, end, (name + op).encode()
    return None


def _terminal(graph, loop, guard, prefix):
    body = guard.iftrue.block_items or []
    if len(body) == 1 and isinstance(body[0], c.Break):
        return b""
    if (
        not body
        or not isinstance(body[-1], c.Return)
        or graph.fd.body.block_items[-1] is not loop
        or any(isinstance(x, (c.Break, c.Label, c.Decl, c.Typedef)) for x in prefix)
        or any(isinstance(x, (c.Label, c.Break)) for x in q.walk(guard.iftrue))
    ):
        return None
    unit = graph.unit
    start, end = _span(unit, guard.iftrue)
    if len(body) == 1 and body[0].expr is None:
        return b""
    outer = {
        x.name
        for x in graph.fd.body.block_items
        + list(graph.fd.decl.type.args.params if graph.fd.decl.type.args else [])
        if isinstance(x, c.Decl)
    }
    if any(isinstance(x, (c.Typedef, c.Decl)) and x.name in outer for x in body):
        return None
    if body[-1].expr is None:
        end = _span(unit, body[-1])[0] + 1
    lines = unit.text[start + 1 : end - 1].strip(b"\n ").splitlines()
    indent = _indent(unit, loop)
    return b"\n" + indent + b"\n".join(line.removeprefix(b"    ") for line in lines)


def _indent(unit, node):
    start = _span(unit, node)[0]
    return unit.text[unit.text.rfind(b"\n", 0, start) + 1 : start]


def _dead_exit(graph, guard, node, exits):
    unit = graph.unit
    return (
        isinstance(guard, c.If)
        and not guard.iffalse
        and isinstance(guard.iftrue, c.Compound)
        and isinstance(guard.cond, c.BinaryOp)
        and guard.cond.op == "=="
        and isinstance(guard.cond.right, c.Constant)
        and guard.cond.right.value == "0"
        and isinstance(node.lvalue, c.ID)
        and isinstance(guard.cond.left, c.ID)
        and unit.sema[node.lvalue].ref == unit.sema[guard.cond.left].ref
        and unit.sema[node.lvalue].ref in graph.own
        and q.key(node.lvalue, unit, converted=False)
        == q.key(node.rvalue.left, unit, converted=False)
        and guard.cond in exits
        and unit.sema[node.lvalue].ref not in exits[guard.cond]
        and _plain(unit, guard.cond)
    )


def _countdown(graph, loop, steps, exits):
    if loop.init or loop.cond or loop.next or not isinstance(loop.stmt, c.Compound):
        return None
    items = loop.stmt.block_items or []
    if len(items) < 3 or items[-1] not in steps:
        return None
    return _render(graph, loop, items, steps[items[-1]], exits)


def _render(graph, loop, items, step, exits):
    unit = graph.unit
    guard, node = items[-2:]

    if not _dead_exit(graph, guard, node, exits) or any(
        unit.source(x) is None for x in (loop, loop.stmt, guard, guard.iftrue)
    ):
        return None
    prefix = [x for stmt in items[:-2] for x in q.walk(stmt, q.TYPES)]
    if any(isinstance(x, (c.Continue, c.Decl, c.Typedef)) for x in prefix):
        return None
    tail = _terminal(graph, loop, guard, prefix)
    if tail is None:
        return None
    init = _initial(graph, loop, node, guard, step)
    return _emit(unit, loop, step, tail, init)


def _initial(graph, loop, node, guard, step):
    items = graph.fd.body.block_items
    if len(items) < 2 or items[-1] is not loop:
        return None
    decl = items[-2]
    unit = graph.unit
    if not (
        isinstance(decl, c.Decl)
        and isinstance(decl.init, c.Constant)
        and unit.sema[decl].ref == unit.sema[node.lvalue].ref
        and _plain(unit, decl)
    ):
        return None
    initial = _constant(decl.init)
    if initial is None or initial % 256 == (255 if step[1] == "--" else 1):
        return None
    if any(isinstance(x, c.Label) for x in q.walk(loop)) or any(
        isinstance(x, c.ID) and unit.sema[x].ref == unit.sema[decl].ref
        for x in q.walk(guard.iftrue)
    ):
        return None
    begin, end = _span(unit, decl)
    if (
        _indent(unit, decl).strip()
        or unit.text[end : _span(unit, loop)[0]].strip() != b";"
    ):
        return None
    return begin, unit.text[begin:end]


def _emit(unit, loop, step, tail, init):
    guard = loop.stmt.block_items[-2]
    start, end = _span(unit, loop)

    head = _span(unit, loop.stmt)[0]
    indent = _indent(unit, loop)
    if indent.strip() or b"".join(unit.text[start:head].split()) != b"for(;;)":
        return None
    name, op = step
    limit = "0xFF" if op == "--" else "1"
    body = unit.text[head : _span(unit, guard)[0]].rstrip()
    if init:
        header = b"for (" + init[1] + f"; {name} != {limit}; {op}{name}) ".encode()
        return init[0], end, header + body + b"\n" + indent + b"}" + tail
    return (
        start,
        end,
        b"do "
        + body
        + b"\n"
        + indent
        + f"  {op}{name};".encode()
        + b"\n"
        + indent
        + f"}} while ({name} != {limit});".encode()
        + tail,
    )


def _edits(graph, sites):
    live = graph.liveness()
    exits = {
        graph.cfg.nodes[i]: live[graph.cfg.succ[i][0]]
        for i in graph.cfg.order
        if len(graph.cfg.succ[i]) == 2
    }
    blocks = [x for x in q.walk(graph.fd.body, q.TYPES) if isinstance(x, c.Compound)]
    steps = {
        s: step
        for block in blocks
        for s in block.block_items or []
        if (step := _step(graph.unit, s, sites))
    }
    for block in blocks:
        previous = None
        for node in block.block_items or []:
            if isinstance(node, c.For):
                yield _countdown(graph, node, steps, exits)
            if node in steps:
                yield _advance(graph, previous, node, steps[node])
            previous = node


def rewrite(unit, entry="play"):
    """Return C bytes with disjoint cursor reductions, preserving untouched text."""

    rows = inventory(unit, entry)
    text = unit.c.text
    candidates = list(wordstep.edits(unit, rows))
    for fd in unit.functions:
        sites = {
            (r["line"], r["cell"])
            for r in rows
            if r["function"] == fd.decl.name and r["kind"] != "word"
        }
        if sites:
            candidates.extend(filter(None, _edits(unit.flow(fd), sites)))
    return apply_edits(text, candidates)


def apply_edits(text, candidates):
    """Splice independent edits without discarding comments or directives."""
    result = bytearray()
    cursor = 0
    for start, end, replacement in sorted(candidates):
        if start < cursor or any(
            tok in text[start:end] for tok in (b"/*", b"//", b"#")
        ):
            continue
        result.extend(text[cursor:start])
        result.extend(replacement)
        cursor = end
    result.extend(text[cursor:])
    return bytes(result)
