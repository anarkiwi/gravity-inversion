# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Split-byte stream steps with a saved carry, conditional carry or overflow trap."""

from collections import defaultdict

from pycparser import c_ast as c

from wayward_eagle.c import query as q, text
from wayward_eagle.cursors import CursorIndex, _constant, _path, source_text
from recovery.records import Position, _address, _high_updates
from recovery.machines import analyze


def _positions(index):
    cfg = index.graph.cfg
    for i in cfg.order:
        if (root := cfg.nodes[i]) is not None:
            for access, _, sub in q.subscripts(root):
                for low, high in _address(index, i, sub):
                    if index.cell(low[1]) != index.cell(high[1]):
                        yield Position(low, high, i, access)


def _threshold(index, i, test, cell, width):
    """Origin of a byte test equivalent to overflow on addition."""
    if not isinstance(test, c.BinaryOp):
        return None
    if test.op == ">" or (test.op == "==" and width == 1):
        bound = 255 - width if test.op == ">" else 255
    elif test.op == ">=":
        bound = 256 - width
    else:
        return None
    load, old = index.source(i, test.left)
    if index.cell(old) == cell and _constant(test.right) == bound:
        return load
    return None


def _straight(cfg, start, end, blocked):
    """A contiguous sequence of single-entry evaluations without intervening calls."""
    seen = set()
    while start != end:
        if start in blocked or start in seen or len(cfg.succ[start]) != 1:
            return False
        seen.add(start)
        start = cfg.succ[start][0]
        if len(cfg.pred[start]) != 1 or (
            start != end and cfg.nodes[start] is not None and q.calls(cfg.nodes[start])
        ):
            return False
    return True


def _saved(index, step, upper, writes):
    cfg = index.graph.cfg
    i, _, low, _, width = step
    for j, load, (v, expr) in _high_updates(index, upper):
        k, test = index.definition(v, expr) or (v, expr)
        old = _threshold(index, k, test, low, width)
        if (
            old is not None
            and _straight(cfg, old, i, writes)
            and _straight(cfg, i, j, writes - {i})
            and _straight(cfg, load, j, writes - {i})
        ):
            yield "saved-carry", [i, j]


def _carry(index, step, upper):
    """Recover the carry of a fixed-width low byte update."""
    cfg = index.graph.cfg
    i, _, low, origin, width = step
    high = index.cell(upper)
    writes = index.writes[low] | index.writes[high]
    if not _straight(cfg, origin, i, writes):
        return
    yield from _saved(index, step, upper, writes)
    if len(cfg.succ[i]) != 1:
        return
    guard = cfg.succ[i][0]
    arms = cfg.succ[guard]
    if (
        len(arms) != 2
        or _threshold(index, guard, cfg.nodes[guard], low, width) != origin
    ):
        return
    yes = arms[0]
    if isinstance(cfg.nodes[yes], c.FuncCall) and not cfg.succ[yes]:
        yield "overflow-trap", [i]
    for j in _increments(index, guard, high, writes):
        yield "conditional-carry", [i, j]


def _increments(index, guard, high, writes):
    cfg = index.graph.cfg
    yes, no = cfg.succ[guard]
    for j, _, key, load, stride in index.steps:
        if (
            key == high
            and stride == 1
            and _straight(cfg, yes, load, writes)
            and _straight(cfg, load, j, writes)
            and not _path(cfg, no, j, {guard})
        ):
            yield j


def _linked(index, pos, update, end):
    """The composed address is used before or after this advance without an overwrite."""
    cfg = index.graph.cfg
    stops = index.writes[index.cell(pos.low[1])] | index.writes[index.cell(pos.high[1])]
    for start, finish in ((cfg.entry, update), (end, cfg.exit)):
        blocked = stops - {start}
        if _path(cfg, pos.lookup, finish, blocked) and all(
            _path(cfg, start, load, blocked) and _path(cfg, load, pos.lookup, blocked)
            for load, _ in pos[:2]
        ):
            return True
    return False


def _calls(index, helper):
    unit = index.unit
    cfg = index.graph.cfg
    for i in cfg.order:
        n = cfg.nodes[i]
        if (
            isinstance(n, c.FuncCall)
            and q.callee(n) == helper.graph.fd.decl.name
            and unit.sema[n.name].ref == unit.sema[helper.graph.fd.decl].ref
        ):
            yield i


def _witnesses(reader, pos, owner, stores):
    if reader is owner:
        if _linked(reader, pos, stores[0], stores[-1]):
            yield None
        return
    for call in _calls(reader, owner):
        if _linked(reader, pos, call, call):
            yield reader.unit.line(reader.graph.cfg.nodes[call])


def _records(report):
    for m in report["machines"]:
        if not m.get("high"):
            continue
        widths = sorted(
            {e["stride"] for e in m["transitions"] if e["kind"] == "advance"}
        )
        yield {
            "function": m["function"],
            "line": m["advance"],
            "cell": m["cell"],
            "high": m["high"],
            "stride": widths[0] if len(widths) == 1 else widths,
            "evidence": {
                "kind": "record",
                "reads": m["accesses"],
                "stores": m["stores"],
            },
        }


def _steps(helpers):
    owners = defaultdict(list)
    for owner in helpers.values():
        for step in owner.steps:
            if 0 < step[-1] < 256:
                owners[step[2]].append((owner, step))
    for reader in helpers.values():
        groups = defaultdict(list)
        for pos in _positions(reader):
            groups[reader.cell(pos.low[1]), reader.cell(pos.high[1])].append(pos)
        for (low, _), positions in groups.items():
            for owner, step in owners[low]:
                for carry in _carry(owner, step, positions[0].high[1]):
                    yield owner, step, carry, reader, positions


def _matched(owner, step, carry, reader, positions):
    kind, stores = carry
    unit = reader.unit
    reads, calls = set(), set()
    for pos in positions:
        for call in _witnesses(reader, pos, owner, stores):
            reads.add(unit.line(pos.access))
            if call is not None:
                calls.add(call)
    if not reads:
        return None
    lines = [unit.line(owner.graph.cfg.nodes[i]) for i in stores]
    return {
        "function": owner.graph.fd.decl.name,
        "line": lines[0],
        "cell": source_text(unit, step[1]),
        "high": text(positions[0].high[1]),
        "stride": step[-1],
        "evidence": {
            "kind": kind,
            "reader": reader.graph.fd.decl.name,
            "reads": sorted(reads),
            "stores": lines,
            "calls": sorted(calls),
        },
    }


def detect(unit, report=None, helpers=None):
    """Identify word cursor candidates by packed address and matched byte updates."""
    if helpers is None:
        helpers = {f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions}
    result = list(
        _records(analyze(unit, helpers=helpers) if report is None else report)
    )
    keys = ("function", "line", "cell", "high")
    covered = {tuple(r[k] for k in keys) for r in result}
    for args in _steps(helpers):
        if (row := _matched(*args)) and tuple(row[k] for k in keys) not in covered:
            result.append(row)
    return result
