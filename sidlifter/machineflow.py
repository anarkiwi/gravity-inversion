"""Source-level effects and their machine owners from a play graph."""

from collections import defaultdict
from pathlib import Path
import tempfile

from sidlifter import (
    csyntax,
    eventlog,
    flowgraph,
    flowsegment,
    machineschedule,
)


def _frontier(graph, owners, seeds):
    """First state families on paths through temporaries and table addresses."""
    found, seen, todo = set(), set(), list(seeds)
    while todo:
        cell = todo.pop()
        if cell in owners:
            found.add(owners[cell])
        elif cell not in seen:
            seen.add(cell)
            todo.extend(graph[cell])
    return sorted(found)


def _families(q):
    roles = flowsegment.roles(q)
    ids = {n: f"{roles[n][0]}_{i}" for i, n in enumerate(sorted(roles))}
    return {
        ids[n]: {
            "role": role,
            "cells": q.nodes[n]["members"],
            "groups": groups,
            "tables": sorted(x for t in tables for x in q.nodes[t]["members"]),
            "gates": controls,
            "gated_machines": sorted(ids[m] for m in gated),
        }
        for n, (role, groups, tables, controls, gated) in roles.items()
    }


def _effects(flow, sites):
    def sources(deps):
        loads = flow.loads(deps) & sites.keys()
        uses.update(loads)
        return sorted({sites[d] for d in loads})

    for key, target in sites.items():
        kind, i = key[:2]
        if kind == "ld":
            continue
        if kind == "io":
            fn, loc, _, (addr, val), _ = flow.calls[i]
        else:
            fn, loc, addr = flow.where[i]
            val = flow.stores[i][1]
        guards = flow.control.get(key, {})
        uses = set()
        yield {
            "function": fn,
            "line": loc[0],
            "column": loc[1],
            "target": target,
            "sources": sources(val),
            "index": sources(addr),
            "guard": {f: sources(d) for f, d in sorted(guards.items())},
            "output": kind == "io",
            "uses": uses,
        }


def _candidates(effect, graph, cells, score):
    dst = effect["target"]
    if dst in cells:
        return [cells[dst]]
    if not effect["output"]:
        consumers = _frontier(graph, cells, [dst])
        if consumers:
            return consumers
    back = graph.reverse(copy=False)
    for inputs in (
        effect["drivers"],
        _frontier(back, cells, effect["sources"]),
        _frontier(back, cells, effect["index"]),
    ):
        if inputs:
            if effect["output"]:
                direct = [m for m in inputs if m.startswith(("modulator_", "program_"))]
                return direct or inputs
            return inputs
    return (score if effect["output"] else []) or _frontier(
        back, cells, (cell for row in effect["guard"].values() for cell in row)
    )


def owner(options):
    """Each distinct shared set has its own step. Unattributed operations stay explicit."""
    options = sorted(set(options))
    if not options:
        return "scheduler"
    if len(options) == 1:
        return options[0]
    return "shared_" + "_".join(x.split("_")[-1] for x in options)


def _partition(graph, families, sites, flow):
    cells = {c: m for m, f in families.items() for c in f["cells"]}
    score = [m for m, f in families.items() if f["role"] == "sequencer"]
    data = flowsegment.flows(graph)
    reads = defaultdict(set)
    effects = {}
    for e in _effects(flow, sites):
        e["tables"] = [s for s in e["sources"] if graph.nodes[s]["kind"] == "song"]
        e["drivers"] = sorted({cells[x] for x in e["sources"] if x in cells})
        options = _candidates(e, data, cells, score)
        e["candidates"] = options
        e["owner"] = owner(options)
        pending = e.pop("uses")
        seen = set()
        while pending:
            key = pending.pop()
            seen.add(key)
            fn, loc, _, index = flow.reads[key]
            reads[fn, *loc].update(options)
            pending.update((flow.loads(index) & flow.reads.keys()) - seen)
        effects.setdefault((e["function"], e["line"], e["column"]), []).append(e)
    back = data.reverse(copy=False)
    for key, cell in sites.items():
        if key[0] == "ld":
            fn, loc, _, _ = flow.reads[key]
            if not reads[fn, *loc]:
                reads[fn, *loc].update(_frontier(back, cells, [cell]))
    return effects, {site: owner(names) for site, names in reads.items()}


def song_labels(header):
    """Header symbols for indexed objects placed separately for each song."""
    objects = defaultdict(list)
    for name, base in eventlog.suffixed(header, "_ORG").items():
        if csyntax.addressed(name, "O"):
            objects[base].append(name)
    return {a: "|".join(sorted(names)) for a, names in objects.items()}


def _unpacked(header):
    """Empty views have a placeholder position, no storage to alias in that block."""
    length, bodies = eventlog.suffixed(header, "_LEN"), csyntax.defines(header)
    detached = {
        name: " " + bodies[name].replace(f"({block} + {position})", f"detached_{name}")
        for name, (block, position) in eventlog.views(header).items()
        if length.get(name) == 0
    }
    symbols = (f"extern unsigned char detached_{name}[];\n" for name in detached)
    return "".join(symbols) + csyntax.redefine(header, detached)


def analyze(source):
    """Families, effect records and users of IR read locations in one translation unit."""
    with tempfile.TemporaryDirectory() as tmp:
        text, header, _ = eventlog.unfolded(
            Path(source).resolve(), Path(tmp), view=_unpacked
        )
    flow, origins = flowgraph.lowered(text, header)
    origins.update(
        {f"detached_{n}": a for n, a in eventlog.suffixed(header, "_ORG").items()}
    )
    sites = {}
    graph, _ = flowgraph.project(
        flow,
        origins,
        labels=song_labels(header),
        entries=["cgen_play"],
        split=True,
        sites=sites,
    )
    families = _families(flowsegment.segment_graph(graph))
    effects, reads = _partition(graph, families, sites, flow)
    consumers = machineschedule.consumers(text, effects)
    for site, name in reads.items():
        if name == "scheduler":
            reads[site] = owner(consumers.get(site, ()))
    return families, effects, reads, consumers
