"""Static dependence layers for contiguous machine transitions in generated C."""

from collections import defaultdict

from deity_informant.effects import Effects

from sidlifter import (
    cflow,
    costs,
)


def _target(node):
    """The direct object written by an assignment, including its entire array."""
    lhs = cflow.strip(node["inner"][0], ("ParenExpr",))
    if lhs["kind"] == "ArraySubscriptExpr":
        base = cflow.strip(lhs["inner"][0], ("ParenExpr",))
        if base.get("castKind") != "ArrayToPointerDecay":
            return None
        lhs = cflow.strip(base["inner"][0], ("ParenExpr",))
    return lhs if lhs["kind"] == "DeclRefExpr" else None


def _boundary(node):
    for n, _ in costs.walk(node):
        kind = n.get("kind")
        if kind == "CallExpr":
            return "call"
        if n is not node and (
            n.get("opcode") in cflow.ASSIGNS or kind == "CompoundAssignOperator"
        ):
            return "nested update"
        ty = n.get("type", {})
        if any(
            q in ty.get("desugaredQualType", ty.get("qualType", ""))
            for q in ("volatile", "_Atomic")
        ):
            return "ordered access"
        if "expansionLoc" in n.get("range", {}).get("begin", {}):
            return "macro expansion"
        if kind == "ImplicitCastExpr" and n.get("castKind") == "LValueToRValue":
            if cflow.strip(n["inner"][0])["kind"] != "DeclRefExpr":
                return "indirect or indexed read"
    return None


def _access(node):
    target = _target(node)
    reason = _boundary(node) if target else "indirect store"
    if reason:
        return Effects(barrier=True), reason
    reads = frozenset(
        n["referencedDecl"]["name"]
        for n, _ in costs.walk(node)
        if n.get("kind") == "DeclRefExpr"
        and (n is not target or node.get("opcode") != "=")
    )
    return Effects(reads, frozenset([target["referencedDecl"]["name"]])), None


def _layers(run):
    """Foata normal form with edges labelled by the conflicting objects."""
    writers = {}
    readers = defaultdict(set)
    levels = []
    edges = []
    for j, (name, access) in enumerate(run):
        cells = access.reads | access.writes
        prior = {writers[c] for c in cells if c in writers}
        for cell in access.writes:
            prior.update(readers.pop(cell, ()))
            writers[cell] = j
        for cell in access.reads - access.writes:
            readers[cell].add(j)
        for i in sorted(prior):
            earlier, prev = run[i]
            edges.append([earlier, name, sorted(prev.conflicts(access))])
        levels.append(max((levels[i] + 1 for i in prior), default=0))
    layers = [[] for _ in range(max(levels) + 1)]
    for (name, _), level in zip(run, levels):
        layers[level].append(name)
    return {"layers": [sorted(layer) for layer in layers], "edges": sorted(edges)}


def order(unit, transitions):
    """One representative per commutation class. Never cross a scheduler statement."""
    blocks = defaultdict(dict)
    barriers = {}
    for node, name in transitions:
        parent = unit.parent[node["id"]]
        if parent["kind"] != "CompoundStmt":
            barriers[name] = "embedded or guarded"
        elif node["kind"] == "CallExpr":
            barriers[name] = "device write"
        else:
            blocks[parent["id"]][node["id"]] = name
    runs = []
    for names in blocks.values():
        first = next(iter(names))
        run = []
        for n in unit.parent[first]["inner"]:
            name = names.get(n["id"])
            if name:
                access, reason = _access(n)
                if not access.barrier:
                    run.append((name, access))
                    continue
                barriers[name] = reason
            if run:
                runs.append(_layers(run))
                run = []
        if run:
            runs.append(_layers(run))
    return {"runs": runs, "barriers": barriers}
