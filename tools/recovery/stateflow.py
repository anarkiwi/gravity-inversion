"""Persistent guarded updates of generated C, grouped by declaration and lane."""

from collections import defaultdict

from pycparser import c_ast as c
from wayward_eagle.cursors import CursorIndex, _constant, source_text

from recovery.cross import Site, _storage, call_effects, persistent_updates, witness
from recovery.machines import _alternatives, _branches, _countdowns, _frontier, analyze


def _arithmetic(index, i, key, node):
    """Identify feedback before classifying the operation on the stored value."""
    if node.op in ("+=", "-="):
        return i, "accumulate"
    if node.op != "=":
        return None
    vertex, expr = index.source(i, node.rvalue)
    wrap = False
    if isinstance(expr, c.BinaryOp) and expr.op in ("&", "%"):
        limit = _constant(expr.right)
        if not limit or limit < 0 or (expr.op == "&" and limit & (limit + 1)):
            return None
        wrap = True
        expr = expr.left
    if not isinstance(expr, c.BinaryOp) or expr.op not in ("+", "-"):
        return None
    for old in (expr.left, expr.right) if expr.op == "+" else (expr.left,):
        load, cell = index.source(vertex, old)
        if index.cell(cell) == key:
            return load, "cyclic" if wrap else "accumulate"
    return None


def _dispatches(index):
    """Constant stores selected by an incoming test of the same storage."""
    cfg = index.graph.cfg
    candidates = defaultdict(dict)
    for guard in cfg.order:
        if len(cfg.succ[guard]) < 2:
            continue
        test = cfg.nodes[guard]
        if test in cfg.switches or isinstance(test, (c.ID, c.ArrayRef)):
            value = test
        elif isinstance(test, c.BinaryOp) and test.op in ("==", "!="):
            value = test.right if _constant(test.left) is not None else test.left
        else:
            continue
        load, cell = index.source(guard, value)
        key = index.cell(cell)
        if key in index.writes:
            candidates[key][guard] = load
    for key, tests in candidates.items():
        stops = index.writes[key]
        reach = _frontier(cfg, stops | {cfg.exit})
        for guard, load in tests.items():
            for i in sorted(reach[guard] & stops):
                node = cfg.nodes[i]
                if (
                    isinstance(node, c.Assignment)
                    and node.op == "="
                    and index.cell(node.lvalue) == key
                    and _constant(node.rvalue) is not None
                    and any(i not in reach[j] for j in cfg.succ[guard])
                ):
                    yield i, load, node.lvalue


def _seeds(helpers, kinds):
    for name, index in helpers.items():
        cfg = index.graph.cfg
        timers = {cfg.pred[test][0] for test, _ in _countdowns(index)}
        for i, dest, _, load, stride in index.steps:
            kinds[dest] = "countdown" if i in timers else "step"
            yield name, _storage(index, dest), Site(
                name, i, dest, load, i, stride=stride
            )
        for key, stops in index.writes.items():
            for i in sorted(stops):
                node = cfg.nodes[i]
                if (
                    not isinstance(node, c.Assignment)
                    or node.lvalue in kinds
                    or index.cell(node.lvalue) != key
                ):
                    continue
                if update := _arithmetic(index, i, key, node):
                    load, kinds[node.lvalue] = update
                    yield name, _storage(index, node.lvalue), Site(
                        name, i, node.lvalue, load, i
                    )
        for i, load, dest in _dispatches(index):
            kinds[dest] = "select"
            yield name, _storage(index, dest), Site(name, i, dest, load, i)


def _slice(index, stops, labels):
    """Contract straight-line paths and decisions with identical first effects."""
    cfg = index.graph.cfg
    ends = stops | {cfg.exit}
    reach = _frontier(cfg, ends)
    tests = {i for i, _ in _branches(index, [cfg.entry], stops, reach)}
    timers = dict(_countdowns(index))
    targets = _frontier(cfg, ends | tests)
    nodes = {}
    for i in sorted(tests | reach[cfg.entry]):
        if i == cfg.exit:
            nodes[i] = {"kind": "hold"}
            continue
        expr = cfg.nodes[i]
        node = nodes[i] = {
            "line": index.unit.line(expr),
            "source": source_text(index.unit, expr),
        }
        if i in tests:
            labels_for_test = _alternatives(index, i)
            if i in timers:
                node["countdown"] = timers[i]
                for status in ("expired", "waiting"):
                    labels_for_test[timers[i][status]] += " (" + status + ")"
            node.update(
                kind="guard",
                arms=[
                    {"label": label, "targets": sorted(targets[j])}
                    for label, j in zip(labels_for_test, cfg.succ[i])
                ],
            )
        else:
            node.update(labels.get(i, {"kind": "other write"}))
    return {"start": sorted(targets[cfg.entry]), "nodes": nodes}


def recover(unit, entry="cgen_play"):
    """Combine cursor evidence with isolated cross-call feedback and controller sites."""
    helpers = {f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions}
    if entry not in helpers:
        raise ValueError(f"missing entry {entry}")
    effects = call_effects(helpers)
    report = analyze(unit, entry, helpers=helpers, effects=effects)
    report["state"] = _groups(helpers, effects, entry, report["machines"])
    return report


def _groups(helpers, effects, entry, machines):
    cursors = {(m["function"], m["vertex"]) for m in machines}
    kinds = {}
    groups = {}
    contexts = defaultdict(dict)
    seeds = _seeds(helpers, kinds)
    for site, lane, chain in persistent_updates(helpers, effects, seeds, entry):
        index = helpers[site.function]
        key = _storage(index, site.node)[0], lane
        group = groups.setdefault(
            key,
            {"cell": source_text(index.unit, site.node), "lane": lane, "updates": []},
        )
        kind = "cursor" if (site.function, site.vertex) in cursors else kinds[site.node]
        group["updates"].append(
            {
                "kind": kind,
                "function": site.function,
                "vertex": site.vertex,
                "line": index.unit.line(site.node),
                "calls": list(witness(helpers, site)),
                "stride": site.stride or None,
            }
        )
        _link(contexts[key], chain, kind)
    for key, group in groups.items():
        group["graphs"] = [
            {"function": name, **_slice(helpers[name], stops, labels)}
            for (name, stops), (_, labels) in contexts[key].items()
        ]
    return list(groups.values())


def _link(contexts, chain, kind):
    """Bind call edges to the matching callee and its lane-specific barriers."""
    action = {"kind": kind}
    for name, vertex, stops in reversed(chain):
        key = name, stops
        number, labels = contexts.setdefault(key, (len(contexts), {}))
        labels[vertex] = action
        action = {"kind": "call", "callee": number}
