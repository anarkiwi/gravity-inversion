"""Owners of local computations and control in the lifted scheduler, before SROA."""

from collections import defaultdict

import llvmlite.binding as llvm
import networkx as nx

from sidlifter import irflow


def _reaching(pred, last, block, slot):
    """Last local stores on predecessor paths, stopping a path at its first definition."""
    todo = list(pred.get(block, ()))
    seen = set()
    while todo:
        b = todo.pop()
        if b not in seen:
            seen.add(b)
            if (b, slot) in last:
                yield last[b, slot]
            else:
                todo.extend(pred.get(b, ()))


def _inputs(ins, args, funcs, returns):
    if ins.opcode == "call" and args[-1].name in funcs:
        callee = funcs[args[-1].name]
        yield callee, ins
        yield from zip(callee.arguments, args[:-1])
        for ret in returns[callee]:
            yield ins, ret
    else:
        for arg in args:
            if arg.value_kind in (
                llvm.ValueKind.instruction,
                llvm.ValueKind.argument,
            ):
                yield ins, arg


def _dependencies(fn, funcs, returns, control):
    """Consumer to producer arcs for a function's SSA, locals, calls and branches."""
    ends, _, gates = irflow.control_graph(fn, exits=("ret", "unreachable"))
    slots = {i for b in fn.blocks for i in b.instructions if i.opcode == "alloca"}
    last = {}
    live = []
    for block in fn.blocks:
        b = block.name
        for ins in block.instructions:
            args = list(ins.operands)
            yield ins, fn
            if b in gates.cd:
                parents = [ends[g] for g in gates.cd.predecessors(b)]
                if ins.opcode in ("br", "ret") or (
                    ins.opcode == "call" and args[-1].name == "trap"
                ):
                    control[ins] = parents
                for guard in parents:
                    yield ins, guard
            yield from _inputs(ins, args, funcs, returns)
            if ins.opcode == "store" and args[1] in slots:
                last[b, args[1]] = ins
            if ins.opcode == "load" and args[0] in slots:
                if (b, args[0]) in last:
                    yield ins, last[b, args[0]]
                else:
                    live.append((ins, b, args[0]))
    for ins, b, slot in live:
        for definition in _reaching(gates.pred, last, b, slot):
            yield ins, definition


def consumers(text, effects):
    """Propagate each effect to the inputs and predicates it consumes, including loops."""
    module = llvm.parse_assembly(text)
    funcs = {f.name: f for f in module.functions if not f.is_declaration}
    returns = {
        f: [i for b in f.blocks for i in b.instructions if i.opcode == "ret"]
        for f in funcs.values()
    }
    graph = nx.DiGraph()
    locations = irflow.locations(str(module))
    where = {}
    control = {}
    for fn in funcs.values():
        graph.add_edges_from(_dependencies(fn, funcs, returns, control))
        instructions = (i for b in fn.blocks for i in b.instructions)
        for ins, loc in zip(instructions, locations[fn.name], strict=True):
            where[ins] = (fn.name, *loc)
    return _owners(graph, where, control, effects)


def _owners(graph, where, control, effects):
    dag = nx.condensation(graph)
    owners = defaultdict(set)
    result = defaultdict(set)
    for c in nx.topological_sort(dag):
        members = dag.nodes[c]["members"]
        for ins in members:
            for effect in effects.get(where.get(ins), ()):
                owners[c].update(effect["candidates"])
        for ins in members:
            if ins in where:
                result[where[ins]].update(owners[c])
                if (
                    ins.value_kind == llvm.ValueKind.instruction
                    and where[ins][1] == 0
                    and ins.name
                ):
                    result[where[ins][0], 0, ins.name].update(owners[c])
        for producer in dag[c]:
            owners[producer].update(owners[c])
    for ins, guards in control.items():
        site = where[ins]
        if all(site[1:]) and not result[site]:
            result[site].update(*(owners[dag.graph["mapping"][g]] for g in guards))
    return result
