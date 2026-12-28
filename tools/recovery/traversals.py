# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Bounded cursor traversals within a function or driven by a helper return."""

from typing import NamedTuple

from pycparser import c_ast as c

from wayward_eagle.c import ints, query as q
from wayward_eagle.cursors import constant_value, first_stops, has_path, source_text

from recovery.cross import _bind, _storage, _stops


class Bound(NamedTuple):
    """An equality edge resets the position and the other edge advances it."""

    guard: int
    limit: int
    reset: int
    restart: int
    advance: int
    stride: int


def _after(cfg, i, stops):
    return set().union(*(first_stops(cfg, j, stops) for j in cfg.succ[i]))


def _range(index, cell, bound):
    distance = bound.limit - bound.restart
    names = index.unit.sema[cell].type.canon.split()
    return (
        distance * bound.stride > 0
        and distance % bound.stride == 0
        and all(
            (typ := ints.named(names, bits))
            and typ.holds(bound.limit)
            and typ.holds(bound.restart)
            for bits in ints.MODELS
        )
    )


def _bound(index, step, writes, branch):
    advance = step[0]
    cfg = index.graph.cfg
    guard, limit, done, body = branch
    stops = writes | {guard, cfg.exit}
    if first_stops(cfg, body, stops) != {advance} or not has_path(
        cfg, body, step[3], stops
    ):
        return None
    exits = first_stops(cfg, done, stops)
    if len(exits) != 1:
        return None
    reset = exits.pop()
    n = cfg.nodes[reset]
    if isinstance(n, c.Assignment) and n.op == "=" and index.cell(n.lvalue) == step[2]:
        restart = constant_value(n.rvalue)
        if restart is not None:
            return Bound(guard, limit, reset, restart, advance, step[4])
    return None


def _bounds(index, step, writes):
    for (load, src), guards in index.guards.items():
        if index.cell(src) != step[2]:
            continue
        for branch in guards:
            if load == branch[0] and (bound := _bound(index, step, writes, branch)):
                if _range(index, step[1], bound):
                    yield bound


def _result(cfg, i, writes):
    returns = set(cfg.pred[cfg.exit])
    ends = _after(cfg, i, writes | returns | {cfg.exit})
    if not ends or not ends <= returns - writes:
        return None
    values = {
        (
            constant_value(cfg.nodes[j].expr)
            if isinstance(cfg.nodes[j], c.Return)
            else None
        )
        for j in ends
    }
    return values.pop() if len(values) == 1 else None


def _branch(test, call, value):
    if test is call:
        return bool(value)
    if isinstance(test, c.UnaryOp) and test.op == "!" and test.expr is call:
        return not value
    if isinstance(test, c.BinaryOp) and test.op in ("==", "!="):
        arg = (
            test.right
            if test.left is call
            else test.left if test.right is call else None
        )
        if arg is not None and (literal := constant_value(arg)) is not None:
            return (literal == value) == (test.op == "==")
    return None


def _driver(index, i, call, values, blocked):
    cfg = index.graph.cfg
    if len(cfg.succ[i]) != 2 or any(
        isinstance(n, c.Switch) and n.cond is cfg.nodes[i]
        for n in q.walk(index.graph.fd.body, q.TYPES)
    ):
        return False
    again, done = (_branch(cfg.nodes[i], call, v) for v in values)
    if None in (again, done) or again == done:
        return False
    yes, no = cfg.succ[i]
    repeat, leave = (yes, no) if again else (no, yes)
    stops = blocked | {i, cfg.exit}
    return first_stops(cfg, repeat, stops) == {i} and first_stops(
        cfg, leave, stops
    ) == {cfg.exit}


class _Traversal(NamedTuple):
    helpers: dict
    callers: dict
    blocked: object

    def drivers(self, name, storage, values):
        """Check return polarity and lane binding at each calling decision."""
        base, lane = storage
        for parent, i, call in self.callers[name]:
            caller = self.helpers[parent]
            actual = _bind(caller, call, self.helpers[name], lane)
            if lane and not actual:
                continue
            names = caller.unit.sema[call].type.canon.split()
            if not all(
                (typ := ints.named(names, bits)) and all(typ.holds(v) for v in values)
                for bits in ints.MODELS
            ):
                continue
            if _driver(caller, i, call, values, self.blocked(parent, (base, actual))):
                yield parent, i, {"continue_value": values[0], "exit_value": values[1]}

    def loops(self, name, storage, bound):
        """Find a local back edge or summarize a single iteration for a caller."""
        cfg = self.helpers[name].graph.cfg
        writes = self.blocked(name, storage)
        stops = writes | {bound.guard, cfg.exit}
        if _after(cfg, bound.advance, stops) == {bound.guard} and _after(
            cfg, bound.reset, stops
        ) == {cfg.exit}:
            yield name, bound.guard, {}
        elif first_stops(cfg, cfg.entry, stops) == {bound.guard}:
            values = tuple(
                _result(cfg, i, writes) for i in (bound.advance, bound.reset)
            )
            if None not in values and values[0] != values[1]:
                yield from self.drivers(name, storage, values)

    def rows(self, name, step, storage, bound):
        """Collect indexed accesses inside the bounded body and source locations."""
        index = self.helpers[name]
        cfg = index.graph.cfg
        stops = self.blocked(name, storage) | {bound.guard}
        uses = [
            (i, n, "after")
            for load, i, n in dict.fromkeys(index.lookups.get(step[2], ()))
            if has_path(cfg, bound.guard, load, stops - {bound.guard})
            and has_path(cfg, load, i, stops)
            and has_path(cfg, i, bound.advance, stops)
        ]
        for caller, i, values in self.loops(name, storage, bound):
            yield step[2], uses, {
                "function": name,
                "cell": source_text(index.unit, step[1]),
                "caller": caller,
                "decision": i,
                "decision_line": index.unit.line(
                    self.helpers[caller].graph.cfg.nodes[i]
                ),
                "guard_line": index.unit.line(cfg.nodes[bound.guard]),
                "reset_line": index.unit.line(cfg.nodes[bound.reset]),
                "advance_line": index.unit.line(cfg.nodes[bound.advance]),
                "iterations_from_restart": (bound.limit - bound.restart)
                // bound.stride,
                **bound._asdict(),
                **values,
            }


def traversals(helpers, effects):
    """Link a cursor update site to its loop decision and stop condition."""
    callers, barriers = effects
    context = _Traversal(helpers, callers, _stops(barriers))
    for name, index in helpers.items():
        for step in index.steps:
            storage = _storage(index, step[1])
            for bound in _bounds(index, step, context.blocked(name, storage)):
                yield from context.rows(name, step, storage, bound)
