"""Persistent guarded updates of generated C, grouped by declaration and lane."""

from collections import Counter, defaultdict, deque

from pycparser import c_ast as c
from c_clearly.c import query as q
from c_clearly.cursors import (
    CursorIndex,
    constant_value,
    has_path,
    constant_step,
    source_text,
)

from sidlifter.recovery.cross import (
    Site,
    _stops,
    _storage,
    call_effects,
    persistent_updates,
    witness,
)
from sidlifter.recovery.machines import _alternatives, _frontier, _updates, analyze


def _arithmetic(index, i, key, node):
    """Identify feedback before classifying the operation on the stored value."""
    if node.op in ("+=", "-="):
        return i, "accumulate"
    if node.op != "=":
        return None
    vertex, expr = index.source(i, node.rvalue)
    wrap = False
    if isinstance(expr, c.BinaryOp) and expr.op in ("&", "%"):
        limit = constant_value(expr.right)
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
            value = test.right if constant_value(test.left) is not None else test.left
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
                    and constant_value(node.rvalue) is not None
                    and any(i not in reach[j] for j in cfg.succ[guard])
                ):
                    yield i, load, node.lvalue


def _timers(index):
    """Match post-decrement zero or a saved byte compared with one."""
    cfg = index.graph.cfg
    result = {}
    for step, dest, key, load, stride in index.steps:
        if stride != -1 or index.unit.sema[dest].type.canon != "unsigned char":
            continue
        for test in cfg.succ[step]:
            if cfg.pred[test] != [step] or len(cfg.succ[test]) != 2:
                continue
            node = cfg.nodes[test]
            if node in cfg.switches or q.stored(cfg.nodes[step]) is not dest:
                continue
            expired = _expiry(index, test, key, load)
            if expired is not None:
                result[test] = {
                    "cell": source_text(index.unit, dest),
                    "line": index.unit.line(dest),
                    "expired": expired,
                    "waiting": 1 - expired,
                }
    return result


def _expiry(index, test, key, load):
    expr = index.graph.cfg.nodes[test]
    expired = 1
    limit = 0
    if isinstance(expr, c.BinaryOp) and expr.op in ("==", "!="):
        expired = int(expr.op == "!=")
        value, constant = expr.left, expr.right
        if constant_value(value) is not None:
            value, constant = constant, value
        limit = constant_value(constant)
        expr = value
    elif isinstance(expr, c.UnaryOp) and expr.op == "!":
        expired, expr = 0, expr.expr
    origin, cell = index.source(test, expr)
    if index.cell(cell) == key and (
        (origin == test and limit == 0) or (origin == load and limit == 1)
    ):
        return expired
    return None


def _seeds(helpers, kinds, tests):
    for name, index in helpers.items():
        cfg = index.graph.cfg
        timers = {cfg.pred[test][0] for test in tests[name]}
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


def _guard(index, vertex, targets, timers):
    cfg = index.graph.cfg
    labels = _alternatives(index, vertex)
    node = {"kind": "guard"}
    if vertex in timers:
        node["countdown"] = timers[vertex]
        for status in ("expired", "waiting"):
            labels[timers[vertex][status]] += " (" + status + ")"
    node["arms"] = [
        {"label": label, "targets": sorted(targets[j])}
        for label, j in zip(labels, cfg.succ[vertex])
    ]
    return node


def _terminals(cfg, nodes):
    """Distinguish early holds from returns following a write or call."""
    pending = [j for node in nodes.values() for j in node.get("next", ())]
    after = set()
    while pending:
        i = pending.pop()
        if i not in after:
            after.add(i)
            pending.extend(
                j for arm in nodes.get(i, {}).get("arms", ()) for j in arm["targets"]
            )
    exits = {}
    for i, node in nodes.items():
        edges = (
            [a["targets"] for a in node["arms"]] if "arms" in node else [node["next"]]
        )
        for targets in edges:
            if cfg.exit in targets:
                if i in after or "next" in node:
                    targets[targets.index(cfg.exit)] = len(cfg.nodes)
                    exits[len(cfg.nodes)] = {"kind": "return"}
                else:
                    exits[cfg.exit] = {"kind": "hold"}
    nodes.update(exits)


def _store(root):
    """Only expose a single effect in a declaration or a short-circuit comma arm."""
    if isinstance(root, c.Decl) and isinstance(root.init, c.UnaryOp):
        return root.init
    if (
        isinstance(root, c.BinaryOp)
        and root.op in ("&&", "||")
        and isinstance(root.right, c.ExprList)
        and len(root.right.exprs) == 2
        and sum(q.stored(n) is not None for n in q.walk(root, q.TYPES)) == 1
    ):
        return root.right.exprs[0]
    return root


def _conditional(index, i, targets, nodes, action):
    """Split a short-circuit guard into its bypass, update and trailing test."""
    cfg = index.graph.cfg
    expr = cfg.nodes[i]
    store, test = expr.right.exprs
    write = len(cfg.nodes) + 2 * i + 1
    guard = write + 1
    nodes[i].update(
        _guard(index, i, targets, {}), source=source_text(index.unit, expr.left)
    )
    nodes[i]["arms"][int(expr.op == "||")]["targets"] = [write]
    nodes[write] = {
        **action,
        "line": index.unit.line(store),
        "source": source_text(index.unit, store),
        "next": [guard],
    }
    nodes[guard] = {
        **_guard(index, i, targets, {}),
        "line": index.unit.line(test),
        "source": source_text(index.unit, test),
    }


def _slice(index, labels, timers):
    """Preserve every write and decisions between successive effects."""
    cfg = index.graph.cfg
    ends = labels.keys() | {cfg.exit}
    reach = _frontier(cfg, ends)
    tests = {
        i
        for i in cfg.order
        if i not in ends
        and len(cfg.succ[i]) > 1
        and any(reach[j] != reach[i] for j in cfg.succ[i])
    }
    targets = _frontier(cfg, ends | tests)
    nodes = {}
    for i in sorted(tests | labels.keys()):
        expr = cfg.nodes[i]
        node = nodes[i] = {
            "line": index.unit.line(expr),
            "source": source_text(index.unit, expr),
        }
        if i in tests:
            node.update(_guard(index, i, targets, timers))
        elif isinstance(expr, c.BinaryOp) and labels[i]["kind"] == "step":
            _conditional(index, i, targets, nodes, labels[i])
        else:
            node.update(labels[i])
            node["next"] = sorted(set().union(*(targets[j] for j in cfg.succ[i])))
    _terminals(cfg, nodes)
    return {"start": sorted(targets[cfg.entry]), "nodes": nodes}


def _reloads(index, timers, blocked):
    """Find first stores reached exclusively on the expiry edge of a byte timer."""
    cfg = index.graph.cfg
    for test, timer in timers.items():
        step = cfg.nodes[cfg.pred[test][0]]
        key = index.cell(q.stored(step))
        stops = blocked(index.graph.fd.decl.name, _storage(index, q.stored(step)))
        reach = _frontier(cfg, stops | {cfg.exit})
        expired = reach[cfg.succ[test][timer["expired"]]]
        waiting = reach[cfg.succ[test][timer["waiting"]]]
        for i in expired - waiting - {cfg.exit}:
            node = cfg.nodes[i]
            if (
                isinstance(node, c.Assignment)
                and node.op == "="
                and index.cell(node.lvalue) == key
                and not has_path(cfg, cfg.entry, i, {test})
            ):
                yield i, {"kind": "reload", "timer": test}


def _actions(index, kinds, cursors, timers, blocked):
    """Distinguish feedback, direct replacement and unresolved compound effects."""
    cfg = index.graph.cfg
    actions = {}
    for key, writes in index.writes.items():
        updates = _updates(index, key)
        for i in writes:
            root = cfg.nodes[i]
            store = _store(root)
            dest = q.stored(store)
            if index.cell(dest) != key or q.calls(root):
                continue
            if isinstance(root, c.BinaryOp):
                if (
                    len(cfg.succ[i]) == 2
                    and root not in cfg.switches
                    and (step := constant_step(store))
                    and index.cell(index.source(i, step[0])[1]) == key
                ):
                    actions[i] = {"kind": "step", "stride": step[1]}
            elif dest in kinds:
                actions[i] = {"kind": "cursor" if i in cursors else kinds[dest]}
            elif i in updates:
                actions[i] = {
                    ("operand" if k == "source" else k): v
                    for k, v in updates[i].items()
                    if k not in ("line", "vertex")
                }
            elif isinstance(root, c.Assignment) and root.op == "=":
                actions[i] = {
                    "kind": "load" if isinstance(root.rvalue, c.ArrayRef) else "replace"
                }
    for i, action in _reloads(index, timers, blocked):
        if i in actions and actions[i]["kind"] in ("restart", "load", "replace"):
            actions[i].update(action)
    return actions


class Transitions:
    """Project reachable helpers once per declaration and bound lane."""

    def __init__(self, helpers, effects, bindings, machines):
        self.helpers = helpers
        self.bindings = bindings
        self.blocked = _stops(effects[1])
        self.timers = {name: _timers(idx) for name, idx in helpers.items()}
        kinds = {}
        self.seeds = list(_seeds(helpers, kinds, self.timers))
        cursors = defaultdict(set)
        for machine in machines:
            cursors[machine["function"]].add(machine["vertex"])
        self.actions = {
            name: _actions(idx, kinds, cursors[name], self.timers[name], self.blocked)
            for name, idx in helpers.items()
        }

        for machine in machines:
            actions = self.actions[machine["function"]]
            for event in machine["transitions"]:
                if event["kind"] == "terminate" or event.get("retry"):
                    vertex = event["vertex"]
                    if vertex in actions:
                        actions[vertex].update(
                            {
                                key: value
                                for key, value in event.items()
                                if key in ("kind", "value", "retry", "guard")
                            }
                        )

    def attach(self, groups, entry):
        """Keep incoming witnesses distinct from all reachable transitions."""
        for storage, group in groups.items():
            group["graphs"] = list(self.graphs(entry, storage))
            group["effects"] = dict(
                Counter(
                    node["kind"]
                    for graph in group["graphs"]
                    for node in graph["nodes"].values()
                    if "next" in node and "callee" not in node
                )
            )
            for update in group["updates"]:
                update["kind"] = self.actions[update["function"]][update["vertex"]][
                    "kind"
                ]

    def graphs(self, entry, storage):
        """Bind each direct call to a helper graph and its own return continuation."""
        pending = deque([(entry, storage)])
        ids = {pending[0]: 0}
        while pending:
            name, cell = pending.popleft()
            index = self.helpers[name]
            labels = {}
            for i in sorted(self.blocked(name, cell)):
                dest = q.stored(_store(index.graph.cfg.nodes[i]))
                callees = self.bindings.get((name, cell, i), ())
                action = {"kind": "other write"}
                if index.cell(dest) and _storage(index, dest) == cell:
                    action = self.actions[name].get(i, action)
                elif len(callees) == 1 and (
                    dest is None
                    or (
                        isinstance(dest, c.ID)
                        and index.unit.sema[dest].ref in index.graph.own
                    )
                ):
                    (child,) = callees
                    if child not in ids:
                        ids[child] = len(ids)
                        pending.append(child)
                    action = {"kind": "call", "callee": ids[child]}
                labels[i] = action
            yield {"function": name, **_slice(index, labels, self.timers[name])}


def recover(unit, entry="cgen_play"):
    """Combine cursor evidence with cross-call feedback and controller sites."""
    helpers = {f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions}
    if entry not in helpers:
        raise ValueError(f"missing entry {entry}")
    bindings = defaultdict(set)
    effects = call_effects(helpers, bindings=bindings)
    report = analyze(unit, entry, helpers=helpers, effects=effects)
    groups = {}
    transitions = Transitions(helpers, effects, bindings, report["machines"])
    updates = persistent_updates(
        helpers, effects, transitions.seeds, entry, trailing=True
    )
    for site, lane, _ in updates:
        index = helpers[site.function]
        key = _storage(index, site.node)[0], (
            ("constant", lane) if lane is not None else None
        )
        group = groups.setdefault(
            key,
            {"cell": source_text(index.unit, site.node), "lane": lane, "updates": []},
        )
        group["updates"].append(
            {
                "function": site.function,
                "vertex": site.vertex,
                "line": index.unit.line(site.node),
                "calls": list(witness(helpers, site)),
                "stride": site.stride or None,
            }
        )
    transitions.attach(groups, entry)
    report["state"] = list(groups.values())
    return report
