# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Follow saved positions, returned advances and writes through parameter bindings."""

from collections import defaultdict

from pycparser import c_ast as c

from wayward_eagle.c import query as q
from wayward_eagle.c.flow import bits, parameters
from wayward_eagle.cursors import constant_value, has_path, source_text

from recovery.cross import _bind, _direct, _storage, _stops


def snapshots(index):
    """An indexed read uses a saved position after the position itself has advanced."""
    cfg = index.graph.cfg
    for step, dest, key, origin, stride in index.steps:
        if origin == step:
            continue
        writes = index.writes[key]
        for load, lookup, _ in index.lookups[key]:
            if load != origin or lookup == step:
                continue
            if (
                has_path(cfg, cfg.entry, load, writes)
                and has_path(cfg, load, step, writes)
                and has_path(cfg, step, lookup, writes - {step})
                and has_path(cfg, lookup, cfg.exit, writes)
            ):
                yield step, dest, stride, lookup


def _definitions(index, i, n):
    """Reaching automatic definitions, preserving alternatives at a join."""
    graph = index.graph
    ref = index.unit.sema[n].ref
    for bit in bits(index.reaching[i] & graph.mask.get(ref, 0)):
        d = graph.defs[bit]
        if d.node is None:
            yield i, n
        elif d.must and isinstance(d.node, c.Decl) and d.node.init is not None:
            yield d.vertex, d.node.init
        elif d.must and isinstance(d.node, c.Assignment) and d.node.op == "=":
            yield d.vertex, d.node.rvalue


def _sources(index, i, n, seen=frozenset()):
    """Yield additive sources without following an induction cycle."""
    if n in seen:
        return
    seen = seen | {n}
    if isinstance(n, c.TernaryOp):
        for arm in (n.iftrue, n.iffalse):
            yield from _sources(index, i, arm, seen)
    elif isinstance(n, c.Cast) and index.unit.sema[n].type.canon == "unsigned char":
        yield from _sources(index, i, n.expr, seen)
    elif isinstance(n, c.BinaryOp) and n.op in ("+", "-"):
        if (k := constant_value(n.right)) is not None:
            for j, x, delta in _sources(index, i, n.left, seen):
                yield j, x, delta + (k if n.op == "+" else -k)
    elif isinstance(n, c.ID) and index.unit.sema[n].ref in index.graph.own:
        for j, rhs in _definitions(index, i, n):
            if rhs is n:
                yield i, n, 0
            else:
                yield from _sources(index, j, rhs, seen)
    else:
        yield i, n, 0
        yield from _scratch(index, i, n, seen)


def _scratch(index, i, n, seen):
    """A single dominating store can forward a saved scalar."""
    cfg = index.graph.cfg
    if not isinstance(n, c.ID):
        return
    writes = index.writes.get(index.cell(n), ())
    if len(writes) == 1 and not has_path(cfg, cfg.entry, i, writes):
        (j,) = writes
        store = cfg.nodes[j]
        if isinstance(store, c.Assignment) and store.op == "=":
            yield from _sources(index, j, store.rvalue, seen)


def _project(index, target, parent, call):
    base, lane = target
    bound = _bind(parent, call, index, lane)
    if not lane or bound:
        return base, bound
    return None


def _accesses(index, key, end, stops):
    cfg = index.graph.cfg
    for load, lookup, _ in index.lookups.get(key, ()):
        if (
            has_path(cfg, cfg.entry, load, stops)
            and has_path(cfg, load, lookup, stops)
            and has_path(cfg, lookup, end, stops)
        ):
            yield index.unit.line(cfg.nodes[lookup])


def _returned(helpers, name, target, call, stops):
    child = helpers.get(q.callee(call))
    if (
        not child
        or child.unit.sema[call.name].ref != child.unit.sema[child.graph.fd.decl].ref
    ):
        return
    yield from _returns(helpers[name], child, target, call, stops)


def _returns(caller, child, target, call, stops):
    cfg = child.graph.cfg
    for i in cfg.order:
        ret = cfg.nodes[i]
        if not isinstance(ret, c.Return):
            continue
        for start, n, delta in _sources(child, i, ret.expr):
            if not delta or not child.cell(n):
                continue
            if _project(child, _storage(child, n), caller, call) != target:
                continue
            blocked = stops(child.graph.fd.decl.name, _storage(child, n))
            if not has_path(cfg, start, i, blocked):
                continue
            for line in _accesses(child, child.cell(n), i, blocked):
                yield delta, (child.graph.fd.decl.name,), line


class _Trace:
    def __init__(self, helpers, effects):
        self.helpers = helpers
        self.callers, barriers = effects
        self.stops = _stops(barriers)
        self.params = {
            name: {
                idx.unit.sema[p].ref: i
                for i, p in enumerate(parameters(idx.graph.fd))
                if p in idx.unit.sema
            }
            for name, idx in helpers.items()
        }

    def _calls(self, name, target, arg, chain):
        """Lift a parameter-defined store through direct calls to the consuming function."""
        for parent, vertex, call in self.callers[name]:
            if parent in chain or arg >= len(q.arguments(call)):
                continue
            index = self.helpers[parent]
            if not _direct(index.graph.cfg.nodes[vertex], call):
                continue
            bound = _project(self.helpers[name], target, index, call)
            if bound is None:
                continue
            yield parent, vertex, bound, q.arguments(call)[arg]

    def arguments(self, name, target, arg, chain):
        """Follow caller arguments until a read of the target supplies the new position."""
        for parent, vertex, bound, expr in self._calls(name, target, arg, chain):
            index = self.helpers[parent]
            for source in _sources(index, vertex, expr):
                yield from self._argument(
                    parent, vertex, bound, source, chain + (parent,)
                )

    def _argument(self, name, vertex, target, source, chain):
        start, n, delta = source
        index = self.helpers[name]
        if (
            isinstance(n, c.ID)
            and (arg := self.params[name].get(index.unit.sema[n].ref)) is not None
        ):
            if has_path(
                index.graph.cfg, index.graph.cfg.entry, vertex, self.stops(name, target)
            ):
                for step, path, line in self.arguments(name, target, arg, chain):
                    yield delta + step, path, line
        elif index.cell(n) and _storage(index, n) == target:
            for line in self._reads(name, target, start, vertex, n):
                yield delta, chain, line

    def _reads(self, name, target, start, end, n):
        index = self.helpers[name]
        stops = self.stops(name, target)
        if has_path(index.graph.cfg, start, end, stops):
            yield from _accesses(index, index.cell(n), end, stops)

    def evidence(self, name, i, store):
        """Match caller and callee lanes for each supported transfer."""
        index = self.helpers[name]
        target = _storage(index, store.lvalue)
        for origin, n, offset in _sources(index, i, store.rvalue):
            if isinstance(n, c.FuncCall):
                sources = _returned(self.helpers, name, target, n, self.stops)
            elif (
                isinstance(n, c.ID)
                and (arg := self.params[name].get(index.unit.sema[n].ref)) is not None
            ):
                sources = self.arguments(name, target, arg, (name,))
            else:
                continue
            if not has_path(index.graph.cfg, origin, i, self.stops(name, target)):
                continue
            for delta, chain, line in sources:
                if delta + offset:
                    yield delta + offset, chain, line


def forwarded(helpers, effects):
    """Group candidate widths by destination store, retaining call and lookup witnesses."""
    trace = _Trace(helpers, effects)
    for name, index in helpers.items():
        cfg = index.graph.cfg
        for i in cfg.order:
            store = cfg.nodes[i]
            if (
                not isinstance(store, c.Assignment)
                or store.op != "="
                or not index.cell(store.lvalue)
            ):
                continue
            hits = defaultdict(set)
            for stride, chain, line in trace.evidence(name, i, store):
                hits[stride, chain].add(line)
            if hits:
                widths = sorted({s for s, _ in hits})
                yield {
                    "function": name,
                    "cell": source_text(index.unit, store.lvalue),
                    "line": index.unit.line(store),
                    "stride": widths[0] if len(widths) == 1 else widths,
                    "kind": "forwarded",
                    "evidence": [
                        {"stride": s, "functions": chain, "reads": sorted(lines)}
                        for (s, chain), lines in sorted(hits.items())
                    ],
                }
