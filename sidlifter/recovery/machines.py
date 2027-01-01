# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/c-clearly (Josh Bailey) for the recovery pipeline.
"""Cursor transition evidence and unclassified persistent subscript uses."""

from collections import defaultdict, deque

from pycparser import c_ast as c

from c_clearly.c import query as q
from c_clearly.cursors import (
    CursorIndex,
    indexed,
    source_text,
    has_path,
    constant_value,
)
from sidlifter.recovery.records import records
from sidlifter.recovery.traversals import traversals
from sidlifter.recovery.cross import (
    call_effects,
    links,
    recurrences,
    remaining,
    witness,
)


def _frontier(cfg, stops):
    """First reachable stop vertices on each path, including paths around loops."""
    reachable = [set() for _ in cfg.nodes]
    queue = deque(sorted(stops))
    for i in stops:
        reachable[i].add(i)
    while queue:
        i = queue.popleft()
        for p in cfg.pred[i]:
            if p not in stops and not reachable[i] <= reachable[p]:
                reachable[p].update(reachable[i])
                queue.append(p)
    return reachable


def _event(index, kind, i, **fields):
    return {
        "kind": kind,
        "vertex": i,
        "line": index.unit.line(index.graph.cfg.nodes[i]),
        **fields,
    }


def _updates(index, key):
    cfg = index.graph.cfg
    result = {
        i: _event(index, "advance", i, stride=stride)
        for i, _, cell, _, stride in index.steps
        if cell == key
    }
    for i in sorted(index.writes[key] - result.keys()):
        n = cfg.nodes[i]
        if (
            not isinstance(n, c.Assignment)
            or n.op != "="
            or index.cell(n.lvalue) != key
        ):
            continue
        vertex, rhs = index.source(i, n.rvalue)
        if (value := constant_value(rhs)) is not None:
            result[i] = _event(index, "restart", i, value=value)
        elif isinstance(rhs, c.ArrayRef) and any(
            j == vertex and access is rhs for _, j, access in index.lookups[key]
        ):
            result[i] = _event(
                index, "redirect", i, source=source_text(index.unit, rhs)
            )
    return result


def _before(index, key, advance, load, lookup):
    """A persisted advance followed by a read using the new position."""
    cfg = index.graph.cfg
    writes = index.writes[key]
    return (
        advance != lookup
        and has_path(cfg, cfg.entry, advance, writes)
        and has_path(cfg, advance, load, writes - {advance})
        and has_path(cfg, load, lookup, writes)
        and has_path(cfg, lookup, cfg.exit, writes)
    )


def _matches(index, key, hits, updates):
    cfg = index.graph.cfg
    writes = index.writes[key]
    for load, lookup, access in dict.fromkeys(index.lookups[key]):
        if (lookup, access) in hits:
            continue
        for i, event in updates.items():
            if event["kind"] == "advance" and _before(index, key, i, load, lookup):
                yield i, lookup, access, "before"
            if (
                event["kind"] == "redirect"
                and has_path(cfg, cfg.entry, load, writes)
                and has_path(cfg, load, lookup, writes)
                and has_path(cfg, lookup, i, writes)
                and has_path(cfg, i, cfg.exit, writes - {i})
            ):
                yield i, lookup, access, "after"


def _branches(index, starts, writes, frontier):
    """Find decisions that change which store or unchanged return is reachable."""
    cfg = index.graph.cfg
    pending = list(starts)
    seen = set()
    while pending:
        i = pending.pop()
        if i in seen or i in writes:
            continue
        seen.add(i)
        pending.extend(cfg.succ[i])
        if len(cfg.succ[i]) > 1 and any(
            frontier[j] and frontier[j] != frontier[i] for j in cfg.succ[i]
        ):
            yield i, [sorted(frontier[j]) for j in cfg.succ[i]]


def _termination(index, key, lookup):
    """A stored sentinel forces a future entry test to bypass consumption."""
    cfg = index.graph.cfg
    for (load, src), guards in index.guards.items():
        if index.cell(src) != key:
            continue
        for guard, value, yes, no in guards:
            if (
                has_path(cfg, cfg.entry, load, index.writes[key])
                and not has_path(cfg, cfg.entry, lookup, {guard})
                and has_path(cfg, no, lookup, index.writes[key])
                and not has_path(cfg, yes, lookup, {guard})
                and has_path(cfg, yes, cfg.exit, index.writes[key] | {guard})
            ):
                yield value, guard


def _access(index, i, n, order):
    root = index.graph.cfg.nodes[i]
    kind = "emit" if any(q.stored(x) is n for x in q.walk(root, q.TYPES)) else "consume"
    return _event(index, kind, i, access=source_text(index.unit, n), order=order)


def _machine(index, key, advance, uses, updates):
    cfg = index.graph.cfg
    writes = index.writes[key]
    starts = {i for i, _, order in uses if order == "after"}
    events = [_access(index, i, n, order) for i, n, order in uses]
    frontier = _frontier(cfg, writes | {cfg.exit})
    ends = {advance}
    for i in starts:
        ends.update(frontier[i])
    for i, arms in _branches(index, starts, writes, frontier):
        events.append(
            _event(
                index,
                "branch",
                i,
                test=source_text(index.unit, cfg.nodes[i]),
                targets=arms,
            )
        )
    for i in sorted(starts):
        if cfg.exit in frontier[i]:
            events.append(_event(index, "hold", i, exit=cfg.exit))
    _finish(index, key, starts, events, {i: updates.get(i) for i in ends - {cfg.exit}})
    return {
        "function": index.graph.fd.decl.name,
        "cell": source_text(index.unit, index.cells[key]),
        "advance": index.unit.line(cfg.nodes[advance]),
        "vertex": advance,
        "accesses": [e["line"] for e in events if e["kind"] in ("consume", "emit")],
        "transitions": events,
        "complete": bool(starts) and ends - {cfg.exit} <= updates.keys(),
    }


def _finish(index, key, starts, events, stores):
    gates = dict(pair for i in sorted(starts) for pair in _termination(index, key, i))
    for i in sorted(stores):
        event = stores[i] or _event(index, "unknown", i)
        if event["kind"] == "restart":
            if event["value"] in gates:
                gate = gates[event["value"]]
                event = dict(event, kind="terminate", guard=gate)
            elif any(
                has_path(index.graph.cfg, i, j, index.writes[key] - {i}) for j in starts
            ):
                event = dict(event, retry=True)
        events.append(event)


def _reason(index, key, load):
    if not index.writes[key]:
        return "no-local-write"
    cfg = index.graph.cfg
    if not has_path(cfg, cfg.entry, load, index.writes[key]):
        return "overwritten-before-load"
    if any(cell == key for _, _, cell, _, _ in index.steps):
        return "disconnected-advance"
    return "unclassified-update"


def _function(index, report):
    groups = defaultdict(list)
    covered = defaultdict(set)
    for row in indexed(index):
        key = index.cell(row.cell)
        groups[key, row.advance].append((row.lookup, row.access, "after"))
        covered[key].add((row.lookup, row.access))
    for key, uses in index.lookups.items():
        updates = _updates(index, key)
        for i, lookup, access, order in _matches(index, key, covered[key], updates):
            groups[key, i].append((lookup, access, order))
            covered[key].add((lookup, access))
        for load, i, n in dict.fromkeys(uses):
            if (i, n) not in covered[key]:
                report["unresolved"].append(
                    {
                        "function": index.graph.fd.decl.name,
                        "cell": source_text(index.unit, index.cells[key]),
                        "line": index.unit.line(n),
                        "vertex": i,
                        "reason": _reason(index, key, load),
                        "_node": n,
                        "_key": key,
                    }
                )
    _append(index, groups, report)


def _append(index, groups, report):
    cfg = index.graph.cfg
    for (key, i), uses in groups.items():
        row = _machine(index, key, i, list(dict.fromkeys(uses)), _updates(index, key))
        report["machines"].append(row)
    report["total_conditions"] += sum(len(cfg.succ[i]) > 1 for i in cfg.order)


def _record(rows):
    row = rows[0]
    events = [
        {
            "kind": "consume",
            "line": r["lookup"],
            "vertex": r["lookup_vertex"],
            "order": "before" if r["before"] else "after",
        }
        for r in rows
    ]
    for case in row["cases"]:
        events.append({"kind": "advance", "line": row["advance"][0], **case})
        for child in case["children"]:
            events.append({"kind": "initialize-child", "line": child["reset"], **child})
    return {
        "function": row["function"],
        "cell": row["low"],
        "high": row["high"],
        "advance": row["advance"][0],
        "stores": row["advance"],
        "vertex": row["advance_vertices"][0],
        "accesses": [r["lookup"] for r in rows],
        "transitions": events,
        "complete": False,
    }


def _remote(helpers, report, graph):
    sites = {(m["function"], m["vertex"]): m for m in report["machines"]}
    resolved = set()
    for read, write, order in links(helpers, graph):
        reader, writer = helpers[read.function], helpers[write.function]
        key = write.function, write.vertex
        if key not in sites:
            event = _event(writer, "advance", write.vertex, stride=write.stride)
            sites[key] = {
                "function": write.function,
                "vertex": write.vertex,
                "cell": source_text(writer.unit, write.node),
                "advance": event["line"],
                "accesses": [],
                "transitions": [event],
                "complete": False,
            }
            report["machines"].append(sites[key])
        row = sites[key]
        event = _access(reader, read.vertex, read.node, order)
        event.update(function=read.function, calls=list(witness(helpers, read, write)))
        row["accesses"].append(event["line"])
        row["transitions"].append(event)
        resolved.add((read.node, read.key))
    return resolved


def _loops(helpers, report, graph):
    sites = {(m["function"], m["vertex"]) for m in report["machines"]}
    linked = set()
    loops = []
    for key, uses, row in traversals(helpers, graph):
        site = row["function"], row["advance"]
        if site not in sites:
            if not uses:
                continue
            index = helpers[site[0]]
            report["machines"].append(
                _machine(index, key, site[1], uses, _updates(index, key))
            )
            sites.add(site)
            linked.update((n, key) for _, n, _ in uses)
        loops.append(row)
    report["unresolved"] = [
        u for u in report["unresolved"] if (u["_node"], u["_key"]) not in linked
    ]
    return loops


def _alternatives(index, i):
    """Label normal CFG branches and switch destinations in successor order."""
    cfg = index.graph.cfg
    if cfg.nodes[i] not in cfg.switches:
        return ["true", "false"]
    labels = []
    for vertex in cfg.succ[i]:
        origin = cfg.origin[vertex]
        if isinstance(origin, c.Case):
            labels.append("case " + source_text(index.unit, origin.expr))
        elif isinstance(origin, c.Default):
            labels.append("default")
        else:
            labels.append("unmatched")
    return labels


def _countdowns(index):
    """Associate a saved byte compared to one with its adjacent decrement."""
    cfg = index.graph.cfg
    decrements = {
        (i, dest, key, load)
        for i, dest, key, load, stride in index.steps
        if stride == -1
    }
    if not decrements:
        return
    for (load, cell), tests in index.guards.items():
        key = index.cell(cell)
        if key is None or index.unit.sema[cell].type.canon != "unsigned char":
            continue
        for i, value, zero, waiting in tests:
            if value != 1 or len(cfg.pred[i]) != 1 or cfg.nodes[i] in cfg.switches:
                continue
            step = cfg.pred[i][0]
            root = cfg.nodes[step]
            if cfg.pred[step] != [load] or not isinstance(root, c.Assignment):
                continue
            if (step, root.lvalue, key, load) in decrements:
                yield i, {
                    "cell": source_text(index.unit, cell),
                    "line": index.unit.line(root),
                    "expired": cfg.succ[i].index(zero),
                    "waiting": cfg.succ[i].index(waiting),
                }


def _guards(index, update, stops, countdowns):
    """Find decisions allowing the projected update on only some outgoing edges."""
    cfg = index.graph.cfg
    frontier = _frontier(cfg, stops | {cfg.exit})
    for i, arms in _branches(index, [cfg.entry], stops, frontier):
        if update in frontier[i] and any(arm and update not in arm for arm in arms):
            yield {
                "function": index.graph.fd.decl.name,
                "vertex": i,
                "line": index.unit.line(cfg.nodes[i]),
                "test": source_text(index.unit, cfg.nodes[i]),
                "targets": arms,
                "alternatives": _alternatives(index, i),
                **({"countdown": countdowns[i]} if i in countdowns else {}),
                "update": update,
                "exit": cfg.exit,
            }


def _persistent(helpers, graph, report, entry):
    sites = {
        (m["function"], m["vertex"]) for m in report["machines"] if "high" not in m
    }
    countdowns = {name: dict(_countdowns(idx)) for name, idx in helpers.items()}
    for site, lane, chain in recurrences(helpers, graph, sites, entry):
        index = helpers[site.function]
        yield {
            "function": site.function,
            "vertex": site.vertex,
            "line": index.unit.line(site.node),
            "cell": source_text(index.unit, site.node),
            "lane": lane,
            "stride": site.stride,
            "calls": list(witness(helpers, site)),
            "guards": [
                guard
                for name, update, stops in chain
                for guard in _guards(helpers[name], update, stops, countdowns[name])
            ],
        }


def analyze(unit, entry="play", *, helpers=None, effects=None):
    """Report structural cursor candidates and their uncovered subscript evidence."""
    helpers = helpers or {
        f.decl.name: CursorIndex(unit.flow(f)) for f in unit.functions
    }
    report = {"machines": [], "unresolved": [], "conditions": 0, "total_conditions": 0}
    for index in helpers.values():
        _function(index, report)
    groups = defaultdict(list)
    covered = set()
    for row in records(unit, helpers=helpers):
        name = row["function"]
        groups[name, row["low"], tuple(row["advance_vertices"])].append(row)
        for cell in (row["low"], row["high"]):
            covered.add((name, cell, row["lookup_vertex"]))
    paired = {(name, cell, stores[0]) for name, cell, stores in groups}
    report["machines"] = [
        m
        for m in report["machines"]
        if (m["function"], m["cell"], m["vertex"]) not in paired
    ]
    report["machines"].extend(_record(rows) for rows in groups.values())
    report["unresolved"] = [
        u
        for u in report["unresolved"]
        if (u["function"], u["cell"], u["vertex"]) not in covered
    ]
    effects = effects or call_effects(helpers)
    resolved = _remote(helpers, report, effects)
    loops = _loops(helpers, report, effects)
    report["unresolved"] = list(remaining(helpers, report["unresolved"], resolved))
    report["traversals"] = loops
    decisions = (
        {
            (m["function"], e.get("guard", e["vertex"]))
            for m in report["machines"]
            for e in m["transitions"]
            if e["kind"] in ("branch", "terminate")
        }
        | {(r["function"], r["guard"]) for r in loops}
        | {(r["caller"], r["decision"]) for r in loops}
    )
    report["conditions"] = len(decisions)
    report["persistent"] = list(_persistent(helpers, effects, report, entry))
    decisions.update(
        (g["function"], g["vertex"]) for r in report["persistent"] for g in r["guards"]
    )
    report["combined_conditions"] = len(decisions)
    return report
