# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Loop-carried local indices and persistent streams indexed by those locals."""

from collections import defaultdict

from pycparser import c_ast as c

from wayward_eagle.c import query as q
from wayward_eagle.c.flow import UNEVALUATED, parameters
from wayward_eagle.c.model import INTEGERS
from wayward_eagle.cursors import (
    CursorIndex,
    is_static_array,
    constant_value,
    has_path,
    constant_step,
    source_text,
)


def _expressions(root):
    """Expression subtrees outside type syntax and unevaluated operands."""
    todo = [root]
    while todo:
        node = todo.pop()
        if isinstance(node, c.UnaryOp) and node.op in UNEVALUATED:
            continue
        yield node
        todo.extend(k for k in q.kids(node) if not isinstance(k, q.TYPES))


def _references(unit, expr):
    return {
        unit.sema[n].ref
        for n in _expressions(expr)
        if isinstance(n, c.ID) and n in unit.sema
    }


def _indexed_parameters(graph):
    """Positions of unmodified parameter values reaching direct index expressions."""
    unit, cfg = graph.unit, graph.cfg
    positions = {
        unit.sema[p].ref: i
        for i, p in enumerate(parameters(graph.fd))
        if p in unit.sema and unit.sema[p].ref in graph.own
    }
    for d in graph.defs:
        if d.node is not None:
            positions.pop(d.var, None)
    if not positions:
        return set()
    return {
        positions[ref]
        for i in cfg.order
        if cfg.nodes[i] is not None
        for access in _expressions(cfg.nodes[i])
        if isinstance(access, c.ArrayRef)
        for ref in _references(unit, access.subscript)
        if ref in positions
    }


def _accesses(index, params):
    """Direct and helper-mediated array subscripts by declaration."""
    cfg = index.graph.cfg
    unit = index.unit
    reads = defaultdict(set)
    for i in cfg.order:
        node = cfg.nodes[i]
        if node is None:
            continue
        terms = []
        for x in _expressions(node):
            if isinstance(x, c.ArrayRef):
                terms.append(x.subscript)
            if (
                isinstance(x, c.FuncCall)
                and isinstance(x.name, c.ID)
                and x.name in unit.sema
            ):
                slots = params.get(unit.sema[x.name].ref, ())
                terms.extend(v for j, v in enumerate(q.arguments(x)) if j in slots)
        for term in terms:
            for ref in _references(unit, term):
                reads[ref].add(i)
    return reads


def _region(index, definition, bit):
    """Vertices on paths from this update back to itself without a redefinition."""
    graph = index.graph
    cfg = graph.cfg
    seen = set()
    pending = list(cfg.pred[definition.vertex])
    while pending:
        i = pending.pop()
        if (
            i in seen
            or definition.var in graph.facts[i].stores
            or not index.reaching[i] & bit
        ):
            continue
        seen.add(i)
        pending.extend(cfg.pred[i])
    return seen


class _LoopIndex(CursorIndex):
    """Allow a varying lane only inside a single local iteration."""

    def cell(self, n):
        if (
            isinstance(n, c.ArrayRef)
            and isinstance(n.subscript, c.ID)
            and self.unit.sema[n.subscript].ref in self.graph.own
            and self.unit.sema[n].type.canon in INTEGERS
            and is_static_array(self.unit, n.name)
        ):
            return q.key(n, self.unit, converted=False)
        return super().cell(n)

    def lines(self, vertices):
        """Source locations of the evidence in this function."""
        return sorted({self.unit.line(self.graph.cfg.nodes[i]) for i in vertices})

    def row(self, i, stride, uses, guards):
        """One update with the index expressions it feeds and tests of the cursor."""
        cell = q.stored(self.graph.cfg.nodes[i])
        return {
            "kind": "lane" if isinstance(cell, c.ArrayRef) else "local",
            "function": self.graph.fd.decl.name,
            "line": self.unit.line(self.graph.cfg.nodes[i]),
            "cell": source_text(self.unit, cell),
            "stride": stride,
            "evidence": {
                "access_lines": self.lines(uses),
                "guard_lines": self.lines(guards),
            },
        }

    def lanes(self, ref, cycle):
        """A lane advances and either its old or its updated value indexes data."""
        cfg = self.graph.cfg
        outside = cfg.reachable - cycle
        for i, dest, key, load, stride in self.steps:
            if (
                i not in cycle
                or not isinstance(dest, c.ArrayRef)
                or not isinstance(dest.subscript, c.ID)
            ):
                continue
            if self.unit.sema[dest.subscript].ref != ref or not has_path(
                cfg, load, i, outside | self.writes[key]
            ):
                continue
            uses = {
                j
                for v, j, _ in self.lookups[key]
                if v in cycle
                and j in cycle
                and has_path(cfg, v, j, outside)
                and (
                    has_path(cfg, i, v, outside | (self.writes[key] - {i}))
                    or has_path(cfg, v, i, outside | self.writes[key])
                )
            }
            if uses:
                guards = [
                    j
                    for j in cycle
                    if len(cfg.succ[j]) > 1
                    and any(
                        origin == key and load in cycle
                        for term in q.walk(cfg.nodes[j], q.TYPES)
                        if isinstance(term, (c.ID, c.ArrayRef))
                        for origin, load in self.origins(j, term)
                    )
                ]
                row = self.row(i, stride, uses, guards)
                row["evidence"]["reset_lines"] = self.lines(
                    j
                    for j in cycle & self.writes[key]
                    if isinstance(n := cfg.nodes[j], c.Assignment)
                    and n.op == "="
                    and self.cell(n.lvalue) == key
                    and constant_value(n.rvalue) == 0
                    and has_path(cfg, i, j, outside | (self.writes[key] - {i}))
                )
                yield row

    def rows(self, params):
        """Match a constant self-step to an access on its own back edge."""
        cfg = self.graph.cfg
        reads = _accesses(self, params)
        for j, d in enumerate(self.graph.defs):
            i, n = d.vertex, d.node
            if not (
                d.must
                and n is cfg.nodes[i]
                and self.reaching[i] & (1 << j)
                and isinstance(q.stored(n), c.ID)
                and d.var in reads
            ):
                continue
            step = constant_step(n)
            if (
                not step
                or not isinstance(step[0], c.ID)
                or self.unit.sema[step[0]].ref != d.var
            ):
                continue
            cycle = _region(self, d, 1 << j)
            uses = cycle & reads[d.var]
            if uses:
                guards = [
                    k
                    for k in cycle
                    if len(cfg.succ[k]) > 1 and d.var in self.graph.facts[k].reads
                ]
                yield self.row(i, step[1], uses, guards)
                yield from self.lanes(d.var, cycle)


def detect(unit, helpers=None):
    """Find locally advancing array indices and their per-lane position updates."""
    graphs = [
        unit.flow(fd) if helpers is None else helpers[fd.decl.name].graph
        for fd in unit.functions
    ]
    params = {unit.c.sema[g.fd].ref: _indexed_parameters(g) for g in graphs}
    return sorted(
        (
            row
            for graph in graphs
            if any(isinstance(n, (*q.LOOPS, c.Label)) for n in graph.cfg.origin)
            for row in _LoopIndex(graph).rows(params)
        ),
        key=lambda r: (r["line"], r["cell"]),
    )
