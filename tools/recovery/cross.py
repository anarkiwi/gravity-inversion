# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Match persistent subscript uses to advances through direct call sites."""

from collections import defaultdict, deque
from typing import NamedTuple

from pycparser import c_ast as c

from wayward_eagle.c import ints, query as q
from wayward_eagle.c.flow import parameters
from wayward_eagle.cursors import is_static_array, constant_value, has_path, source_text


class Site(NamedTuple):
    """One use or update projected to a caller's CFG."""

    function: str
    vertex: int
    node: c.Node
    start: int
    end: int
    key: tuple = ()
    calls: tuple = ()
    stride: int = 0
    context: tuple = ()


def _lane(index, n):
    if (value := constant_value(n)) is not None:
        return ("constant", value)
    if isinstance(n, c.ID) and index.unit.sema[n].ref in index.stable:
        return ("variable", index.unit.sema[n].ref)
    return None


def _storage(index, n):
    if isinstance(n, c.ArrayRef):
        return q.key(n.name, index.unit, converted=False), _lane(index, n.subscript)
    return index.cell(n), None


def _bind(index, call, child, lane):
    if not lane or lane[0] != "variable":
        return lane
    for p, arg in zip(parameters(child.graph.fd), q.arguments(call)):
        if p in child.unit.sema and child.unit.sema[p].ref == lane[1]:
            if child.unit.sema[p].type.canon == index.unit.sema[arg].type.canon:
                return _lane(index, arg)
            names = child.unit.sema[p].type.canon.split()
            if (value := constant_value(arg)) is not None and all(
                (typ := ints.named(names, bits)) and typ.holds(value)
                for bits in ints.MODELS
            ):
                return ("constant", value)
    return None


def _local_effects(index, helpers, callers):
    name = index.graph.fd.decl.name
    cfg = index.graph.cfg
    for i in cfg.order:
        root = cfg.nodes[i]
        if root is not None:
            for n in q.walk(root, q.TYPES):
                if isinstance(n, c.FuncCall) and (child := q.callee(n)) in helpers:
                    if (
                        index.unit.sema[n.name].ref
                        == index.unit.sema[helpers[child].graph.fd].ref
                    ):
                        callers[child].append((name, i, n))
                dest = q.stored(n)
                if dest is None:
                    continue
                if index.cell(dest):
                    yield i, _storage(index, dest)
                elif isinstance(dest, c.ArrayRef) and is_static_array(
                    index.unit, dest.name
                ):
                    yield i, (
                        q.key(dest.name, index.unit, converted=False),
                        ("unknown",),
                    )


def _direct(root, call):
    if isinstance(root, c.Decl):
        root = root.init
    elif isinstance(root, c.Assignment):
        root = root.rvalue
    elif isinstance(root, c.Return):
        root = root.expr
    return root is call


def call_effects(helpers, *, bindings=None):
    """Direct callers and transitive storage write barriers."""
    callers = defaultdict(list)
    effects = defaultdict(set)
    barriers = defaultdict(set)
    for name, index in helpers.items():
        for i, storage in _local_effects(index, helpers, callers):
            effects[name].add(storage)
            barriers[name, storage].add(i)
    pending = deque((name, s) for name, values in effects.items() for s in values)
    while pending:
        child, (base, lane) = pending.popleft()
        for name, i, call in callers[child]:
            bound = _bind(helpers[name], call, helpers[child], lane)
            storage = base, (bound or ("unknown",)) if lane else None
            barriers[name, storage].add(i)
            if bindings is not None and _direct(helpers[name].graph.cfg.nodes[i], call):
                bindings[name, storage, i].add((child, (base, lane)))
            if storage not in effects[name]:
                effects[name].add(storage)
                pending.append((name, storage))
    return callers, barriers


def _local(helpers):
    for name, index in helpers.items():
        for i, n, _, origin, stride in index.steps:
            yield name, _storage(index, n), Site(name, i, n, origin, i, stride=stride)
        for key, uses in index.lookups.items():
            if not index.writes[key]:
                storage = _storage(index, index.cells[key])
                for load, i, n in dict.fromkeys(uses):
                    yield name, storage, Site(name, i, n, load, i, key)


def _through(cfg, stops, site, *, trailing=False):
    return (
        has_path(cfg, cfg.entry, site.start, stops)
        and has_path(cfg, site.start, site.end, stops)
        and has_path(cfg, site.end, cfg.exit, set() if trailing else stops - {site.end})
    )


def _stops(barriers):
    """Different dynamic lane expressions may alias even when their names differ."""
    all_lanes = defaultdict(set)
    variable = defaultdict(set)
    for (name, (base, lane)), vertices in barriers.items():
        if lane:
            all_lanes[name, base].update(vertices)
            if lane[0] != "constant":
                variable[name, base].update(vertices)

    def stops(name, storage):
        base, lane = storage
        if lane and lane[0] == "variable":
            return all_lanes[name, base]
        return barriers[name, storage] | variable[name, base]

    return stops


def _project(helpers, graph, seeds, *, trailing=False):
    callers, barriers = graph
    seen = set()
    pending = deque(seeds)
    blocked = _stops(barriers)
    while pending:
        name, storage, site = pending.popleft()
        key = name, storage, site.node, site.key, site.start, site.end
        if key in seen:
            continue
        seen.add(key)
        cfg = helpers[name].graph.cfg
        stops = blocked(name, storage)
        if site.key and site.end in stops:
            continue
        site = site._replace(
            context=((name, site.end, frozenset(stops)),) + site.context
        )
        yield name, storage, site, stops
        if not _through(cfg, stops, site, trailing=trailing):
            continue
        pending.extend(_parents(helpers, callers, name, storage, site))


def _parents(helpers, callers, name, storage, site):
    index = helpers[name]
    base, lane = storage
    for parent, i, call in callers[name]:
        caller = helpers[parent]
        if parent == site.function or any(edge[0] == parent for edge in site.calls):
            continue
        if not _direct(caller.graph.cfg.nodes[i], call):
            continue
        bound = _bind(caller, call, index, lane)
        if lane and not bound:
            continue
        calls = ((parent, i, name),) + site.calls
        yield parent, (base, bound), site._replace(start=i, end=i, calls=calls)


def _order(cfg, stops, read, write):
    if read.end == write.end:
        return None
    if not _through(cfg, stops, write) or not has_path(
        cfg, read.start, read.end, stops
    ):
        return None
    if has_path(cfg, cfg.entry, read.start, stops) and has_path(
        cfg, read.end, write.start, stops
    ):
        return "after"
    if has_path(cfg, write.end, read.start, stops - {write.end}) and has_path(
        cfg, read.end, cfg.exit, stops
    ):
        return "before"
    return None


def links(helpers, graph=None):
    """Yield one call-chain witness per remote access and advance pair."""
    if graph is None:
        graph = call_effects(helpers)
    groups = defaultdict(lambda: ([], []))
    seen = set()
    for name, storage, site, stops in _project(helpers, graph, _local(helpers)):
        reads, writes = groups[name, storage]
        if site.stride:
            writes.append(site)
            pairs = ((r, site) for r in reads)
        else:
            reads.append(site)
            pairs = ((site, w) for w in writes)
        for read, write in pairs:
            key = read.node, read.key, write.node
            if key in seen or read.function == write.function:
                continue
            if order := _order(helpers[name].graph.cfg, stops, read, write):
                seen.add(key)
                yield read, write, order


def _isolated(helpers, site):
    """No second effect in a projected call or conditional subexpression update."""
    for name, vertex, _ in site.context:
        index = helpers[name]
        root = index.graph.cfg.nodes[vertex]
        if name == site.function and q.stored(root) is not site.node:
            return False
        if len(q.calls(root)) != int(name != site.function):
            return False
        for n in q.walk(root, q.TYPES):
            dest = q.stored(n)
            if dest is not None and dest is not site.node:
                if (
                    not isinstance(dest, c.ID)
                    or index.unit.sema[dest].ref not in index.graph.own
                ):
                    return False
    return True


def recurrences(helpers, graph, sites, entry):
    """Project a single fixed advance from an incoming cell to the next invocation."""
    seeds = (
        (name, storage, site)
        for name, storage, site in _local(helpers)
        if site.stride and (name, site.vertex) in sites
    )
    yield from persistent_updates(helpers, graph, seeds, entry)


def persistent_updates(helpers, graph, seeds, entry, *, trailing=False):
    """Project entry feedback, optionally retaining paths with subsequent stores."""
    if entry not in helpers:
        return
    for name, (_, lane), site, stops in _project(
        helpers, graph, seeds, trailing=trailing
    ):
        if name != entry or (lane and lane[0] != "constant"):
            continue
        if _through(
            helpers[name].graph.cfg, stops, site, trailing=trailing
        ) and _isolated(helpers, site):
            yield site, lane and lane[1], site.context


def witness(helpers, read, write=None):
    """Direct calls ordered from their common caller toward each endpoint."""
    for parent, i, child in read.calls + (write.calls if write else ()):
        index = helpers[parent]
        n = index.graph.cfg.nodes[i]
        yield {
            "function": parent,
            "vertex": i,
            "line": index.unit.line(n),
            "callee": child,
            "source": source_text(index.unit, n),
        }


def remaining(helpers, unresolved, resolved):
    """Describe missing evidence without changing the local reason taxonomy."""
    advances = defaultdict(set)
    for index in helpers.values():
        for _, node, _, _, _ in index.steps:
            base, lane = _storage(index, node)
            advances[base].add(lane)
    for row in unresolved:
        node, key = row.pop("_node"), row.pop("_key")
        if (node, key) in resolved:
            continue
        if row["reason"] == "no-local-write":
            index = helpers[row["function"]]
            base, lane = _storage(index, index.cells[key])
            lanes = advances.get(base)
            if not lanes:
                row["cross"] = "no-base-advance"
            elif (
                lane
                and lane[0] == "constant"
                and all(other[0] == "constant" and other != lane for other in lanes)
            ):
                row["cross"] = "other-constant-slot"
            else:
                row["cross"] = "no-ordered-binding"
        yield row
