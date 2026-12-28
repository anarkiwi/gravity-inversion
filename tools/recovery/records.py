# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Recover record positions and cursor resets in width helpers."""

from collections import defaultdict
from typing import NamedTuple

from pycparser import c_ast as c

from wayward_eagle.c import query as q
from wayward_eagle.c.flow import parameters
from wayward_eagle.cursors import (
    CursorIndex,
    constant_value,
    has_path,
    indexed,
    source_text,
)


def _binary(n, op):
    return isinstance(n, c.BinaryOp) and n.op == op


def _pairs(n, op):
    if _binary(n, op):
        yield n.left, n.right
        yield n.right, n.left


def _lane(n):
    return n.subscript if isinstance(n, c.ArrayRef) else None


class Position(NamedTuple):
    """Snapshot of the two bytes used to form an address."""

    low: tuple
    high: tuple
    lookup: int
    access: c.ArrayRef


def _address(index, i, n):
    while True:
        if isinstance(n, c.Cast) and index.unit.sema[n].type.canon == "unsigned short":
            n = n.expr
        elif (_binary(n, "-") or _binary(n, "+")) and constant_value(
            n.right
        ) is not None:
            n = n.left
        elif _binary(n, "+") and constant_value(n.left) is not None:
            n = n.right
        else:
            break
    if index.unit.sema[n].type.canon == "unsigned short":
        i, n = index.definition(i, n) or (i, n)
    for shift, low in _pairs(n, "|"):
        if not (_binary(shift, "<<") and constant_value(shift.right) == 8):
            continue
        high = shift.left
        if (
            isinstance(high, c.Cast)
            and index.unit.sema[high].type.canon == "unsigned short"
        ):
            high = high.expr
        pair = index.source(i, low), index.source(i, high)
        if all(
            index.cell(x) and index.unit.sema[x].type.canon == "unsigned char"
            for _, x in pair
        ):
            yield pair


def _positions(index):
    cfg = index.graph.cfg
    for i in cfg.order:
        root = cfg.nodes[i]
        if root is None:
            continue
        for access, _, sub in q.subscripts(root):
            for low, high in _address(index, i, sub):
                if index.cell(low[1]) != index.cell(high[1]) and q.equal(
                    _lane(low[1]), _lane(high[1]), index.unit
                ):
                    yield Position(low, high, i, access)


def _stores(index, cell):
    for i in sorted(index.writes.get(index.cell(cell), ())):
        n = index.graph.cfg.nodes[i]
        if (
            isinstance(n, c.Assignment)
            and n.op == "="
            and index.cell(n.lvalue) == index.cell(cell)
        ):
            yield i, n.rvalue


def _same_span(index, a, b):
    i, x = a
    j, y = b
    if any(isinstance(n, c.FuncCall) for n in q.walk(x)):
        return False
    if q.key(x, index.unit, converted=False) != q.key(y, index.unit, converted=False):
        return False
    return all(
        index.definition(i, n) == index.definition(j, n)
        for n in q.walk(x)
        if isinstance(n, c.ID)
    )


class Step(NamedTuple):
    """Stores in execution order, width expression and old byte loads."""

    stores: tuple
    span: tuple
    loads: tuple


def _carry(index, update, old, span, condition):
    j, carry = condition
    k, _ = update
    if _binary(carry, "<"):
        return (
            index.unit.sema[carry.left].type.canon == "unsigned char"
            and index.definition(j, carry.left) == update
            and (
                _same_span(index, (k, span), (j, carry.right))
                or index.source(j, carry.right) == old
            )
        )
    width = constant_value(span)
    return (
        width
        and (_binary(carry, ">") or (width == 1 and _binary(carry, "==")))
        and index.source(j, carry.left) == old
        and constant_value(carry.right) == (255 if carry.op == "==" else 255 - width)
    )


def _high_updates(index, cell):
    for j, rhs in _stores(index, cell):
        v, add = index.definition(j, rhs) or (j, rhs)
        for high, carry in _pairs(add, "+"):
            load, old = index.source(v, high)
            if index.cell(old) == index.cell(cell):
                yield j, load, (v, carry)


def _split_steps(index, pos):
    for i, new in _stores(index, pos.low[1]):
        update = index.definition(i, new) or (i, new)
        k, expr = update
        for old, span in _pairs(expr, "+"):
            low = index.source(k, old)
            if index.cell(low[1]) != index.cell(pos.low[1]):
                continue
            if index.unit.sema[
                new
            ].type.canon != "unsigned char" and not constant_value(span):
                continue
            for j, load, condition in _high_updates(index, pos.high[1]):
                if _carry(index, update, low, span, condition):
                    yield Step((i, j), (k, span), (low[0], load))


def _projected(index, pos):
    for i, new in _stores(index, pos.low[1]):
        k, expr = index.definition(i, new) or (i, new)
        for old, span in _pairs(expr, "+"):
            if (pos.low, pos.high) not in _address(index, k, old):
                continue
            for j, rhs in _stores(index, pos.high[1]):
                v, shift = index.definition(j, rhs) or (j, rhs)
                if not _binary(shift, ">>") or constant_value(shift.right) != 8:
                    continue
                word = shift.left
                if index.unit.sema[word].type.canon != "unsigned short":
                    continue
                source = (
                    (v, word.expr)
                    if isinstance(word, c.Cast)
                    else index.definition(v, word)
                )
                if source and _same_span(index, (k, expr), source):
                    yield Step((i, j), (k, span), (pos.low[0], pos.high[0]))


def _advance_before(index, pos, step):
    cfg = index.graph.cfg
    writes = set().union(
        *(index.writes[index.cell(n)] for _, n in pos[:2] if n is not None)
    )
    first, last = step.stores[0], step.stores[-1]
    if not (
        has_path(cfg, cfg.entry, first, writes)
        and has_path(cfg, first, last, writes - {first})
        and has_path(cfg, last, cfg.exit, writes - {last})
    ):
        return None
    for start, end in zip(step.loads, step.stores):
        if not (
            has_path(cfg, cfg.entry, start, writes - {first})
            and has_path(cfg, start, end, writes - {first})
        ):
            return None
    for start, end, blocked in (
        (cfg.entry, first, writes),
        (last, cfg.exit, writes - {last}),
    ):
        if has_path(cfg, pos.lookup, end, blocked) and all(
            has_path(cfg, start, load, blocked)
            and has_path(cfg, load, pos.lookup, blocked)
            for load, n in pos[:2]
            if n is not None
        ):
            return start == last
    return None


def _native(index):
    for key, lookups in index.lookups.items():
        if not lookups:
            continue
        cell = index.cells[key]
        if index.unit.sema[cell].type.canon != "unsigned short":
            continue
        for i in sorted(index.writes.get(key, ())):
            n = index.graph.cfg.nodes[i]
            if not isinstance(n, c.Assignment) or index.cell(n.lvalue) != key:
                continue
            if n.op == "+=":
                pairs = [(n.lvalue, n.rvalue)]
            elif n.op == "=":
                pairs = _pairs(n.rvalue, "+")
            else:
                continue
            for old, span in pairs:
                origin, source = index.source(i, old)
                if index.cell(source) != key or constant_value(span) is not None:
                    continue
                for load, lookup, access in dict.fromkeys(lookups):
                    yield Position((load, cell), (None, None), lookup, access), Step(
                        (i,), (i, span), (origin,)
                    )


def _candidates(index):
    yield from _native(index)
    for pos in _positions(index):
        for detect in (_split_steps, _projected):
            for step in detect(index, pos):
                yield pos, step


def _family(index, n):
    lane = _lane(n)
    if isinstance(lane, c.ID) and index.unit.sema[lane].ref in index.stable:
        for slot, param in enumerate(parameters(index.graph.fd)):
            if (
                param in index.unit.sema
                and index.unit.sema[param].ref == index.unit.sema[lane].ref
            ):
                return q.key(n.name, index.unit, converted=False), slot
    return index.cell(n), None


def _children(helper, ret, children, call, lane):
    cfg = helper.graph.cfg
    args = q.arguments(call)
    for writes in helper.writes.values():
        for i in sorted(writes):
            n = cfg.nodes[i]
            if not (
                isinstance(n, c.Assignment)
                and n.op == "="
                and constant_value(n.rvalue) == 0
            ):
                continue
            family, slot = _family(helper, n.lvalue)
            if slot is not None and (
                slot >= len(args) or not q.equal(args[slot], lane, helper.unit)
            ):
                continue
            if has_path(cfg, cfg.entry, ret, {i}) or not has_path(
                cfg, i, ret, writes - {i}
            ):
                continue
            for child in children.get((family, slot), ()):
                yield dict(child, reset=helper.unit.line(n))


def _guards(helper, ret):
    cfg = helper.graph.cfg
    tests = {n.cond for n in cfg.origin if isinstance(n, c.If)}
    for i in cfg.order:
        test = cfg.nodes[i]
        if (
            len(cfg.succ[i]) != 2
            or test not in tests
            or has_path(cfg, cfg.entry, ret, {i})
        ):
            continue
        yes, no = (has_path(cfg, j, ret, {i}) for j in cfg.succ[i])
        if yes != no:
            yield {
                "test": source_text(helper.unit, test),
                "taken": yes,
                "line": helper.unit.line(test),
            }


def _returns(helper, children, call, lane):
    cfg = helper.graph.cfg
    cases = []
    for i in cfg.pred[cfg.exit]:
        if i not in cfg.order:
            continue
        n = cfg.nodes[i]
        if not isinstance(n, c.Return) or (value := constant_value(n.expr)) is None:
            return []
        cases.append(
            {
                "stride": value,
                "helper": q.callee(call),
                "return_line": helper.unit.line(n),
                "guards": list(_guards(helper, i)),
                "children": list(_children(helper, i, children, call, lane)),
            }
        )
    return cases


class _Widths(NamedTuple):
    owner: CursorIndex
    helpers: dict
    children: dict
    lane: c.Node

    def choices(self, i, n, seen=frozenset()):
        """Resolve every alternative or discard the entire width expression."""
        if n in seen:
            return []
        seen = seen | {n}
        if (value := constant_value(n)) is not None:
            return [{"stride": value, "children": [], "guards": []}]
        if isinstance(n, c.TernaryOp):
            return self.arms(i, n, seen)
        if (source := self.owner.definition(i, n)) and self.owner.unit.sema[
            n
        ].type.canon == "unsigned char":
            return self.choices(*source, seen)
        if isinstance(n, c.FuncCall) and (helper := self.helpers.get(q.callee(n))):
            return _returns(helper, self.children, n, self.lane)
        return self.addition(i, n, seen)

    def addition(self, i, n, seen):
        """Accumulate constant offsets without wrapping."""
        for var, num in _pairs(n, "+"):
            if (offset := constant_value(num)) is not None and offset >= 0:
                choices = self.choices(i, var, seen)
                for choice in choices:
                    if choice["stride"] < 0:
                        return []
                    choice["stride"] += offset
                return choices
        return []

    def arms(self, i, n, seen):
        """Retain the polarity of the selected conditional expression."""
        cases = []
        for flag, arm in ((True, n.iftrue), (False, n.iffalse)):
            choices = self.choices(i, arm, seen)
            if not choices:
                return []
            for choice in choices:
                choice["guards"].insert(
                    0, {"test": source_text(self.owner.unit, n.cond), "taken": flag}
                )
            cases.extend(choices)
        return cases


def records(unit, helpers=None):
    """Yield JSON witnesses for native and split advances across a translation unit."""
    if helpers is None:
        helpers = {f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions}
    children = defaultdict(list)
    for name, index in helpers.items():
        for child in indexed(index):
            row = {
                "function": name,
                "cell": source_text(unit.c, child.cell),
                "advance": unit.c.line(index.graph.cfg.nodes[child.advance]),
            }
            matches = children[_family(index, child.cell)]
            if row not in matches:
                matches.append(row)
    for name, index in helpers.items():
        for pos, step in _candidates(index):
            before = _advance_before(index, pos, step)
            if before is None:
                continue
            low, high = pos.low[1], pos.high[1]
            cases = _Widths(index, helpers, children, _lane(low)).choices(*step.span)
            if cases and all(0 < case["stride"] < 256 for case in cases):
                yield {
                    "function": name,
                    "low": source_text(unit.c, low),
                    "high": source_text(unit.c, high) if high else None,
                    "lookup": unit.c.line(pos.access),
                    "lookup_vertex": pos.lookup,
                    "advance_vertices": list(step.stores),
                    "before": before,
                    "advance": [
                        unit.c.line(index.graph.cfg.nodes[i]) for i in step.stores
                    ],
                    "cases": sorted(cases, key=lambda case: case["stride"]),
                }
