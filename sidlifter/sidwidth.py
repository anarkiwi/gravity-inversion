"""Logical SID word types and value sources at their physical byte writes."""

from collections import defaultdict
from typing import NamedTuple

from vagrant_moses import memmap, regnames

from sidlifter import (
    cflow,
    costs,
    geometry,
)


class Word(NamedTuple):
    """Significant bits of a logical value and the position of its byte boundary."""

    name: str
    bits: int
    shift: int


_LABELS = {
    "SID_V_FREQ": "frequency",
    "SID_V_PW": "pulse-width",
    "SID_FC": "filter-cutoff",
}
VOICE = regnames.SID.groups[0]


def _offset(address):
    """Return a logical word and byte position for a resolved physical address."""
    reg = regnames.lookup(address)
    if reg is None:
        return None
    return reg.canonical - memmap.SID_BASE - (reg.index or 0) * VOICE.stride


def field(address):
    """Return the logical word and lane at a physical address."""
    part = regnames.value_part(address)
    if part is None or part.name not in _LABELS:
        return None
    boundary = part.shift or part.mask.bit_count()
    return Word(_LABELS[part.name], part.width, boundary), int(part.shift > 0)


def writes(body, form):
    """Resolved SID register offsets, including affine voice selection."""
    ordinal = 0
    for call, _ in costs.walk(body):
        if call.get("kind") != "CallExpr" or costs.callee(call) != "io_write":
            continue
        ordinal += 1
        _, address, value = call["inner"]
        expr = form(address)
        if expr is None:
            continue
        _, stride, base = expr
        offset = _offset(base)
        if offset is not None and (
            not stride
            or (
                stride == VOICE.stride
                and VOICE.base <= base < VOICE.base + VOICE.stride
            )
        ):
            yield ordinal, call, value, offset


def _writes(body, form):
    for ordinal, call, value, offset in writes(body, form):
        if info := field(memmap.SID_BASE + offset):
            yield ordinal, call, value, *info


def _sources(body):
    """All possible scalar producers, including alternatives at branch merges."""
    sources = defaultdict(list)
    for node, _ in costs.walk(body):
        if node.get("kind") == "VarDecl" and node.get("inner"):
            sources[node["id"]].append(node["inner"][-1])
        elif node.get("opcode") == "=" and (key := cflow.target(node)):
            sources[key].append(node["inner"][1])
    return sources


def _walk(root, sources):
    """Follow values, stopping at memory, call, shift and comparison boundaries."""
    pending = [root]
    seen = set()
    while pending:
        node = cflow.strip(pending.pop())
        if node["id"] in seen:
            continue
        seen.add(node["id"])
        yield node
        if node["kind"] == "DeclRefExpr":
            pending.extend(sources.get(node["referencedDecl"]["id"], ()))
        elif node["kind"] == "ConditionalOperator":
            pending.extend(node["inner"][1:])
        elif node.get("opcode") in {"+", "-", "&", "|", "^", "~"}:
            pending.extend(node["inner"])


def _reason(nodes, word, high):
    """Classify evidence without treating a byte write as a lost word."""
    if high and any(
        n.get("opcode") == ">>" and cflow.constant(n["inner"][1]) == word.shift
        for n in nodes
    ):
        return "word-extract"
    ops = {n.get("opcode") for n in nodes}
    if ops & {"+", "-"}:
        if high and ops & {"<", "<=", ">", ">="}:
            return "high-arithmetic-with-comparison"
        return "byte-arithmetic"
    if any(n["kind"] == "ArraySubscriptExpr" for n in nodes):
        return "byte-load"
    if cflow.constant(nodes[0]) is not None:
        return "constant"
    return "other-source"


def findings(unit, defs):
    """One site per typed write, with potential scalar producers in source order."""
    form = geometry.affine(defs)
    for name in unit.fns:
        body = unit.body(name)
        sources = _sources(body)
        for ordinal, call, value, word, high in _writes(body, form):
            nodes = list(_walk(value, sources))
            reason = _reason(nodes, word, high)
            part = "high" if high else "low"
            line = unit.text.count("\n", 0, unit.span(call)[0]) + 1
            inputs = {unit.text.count("\n", 0, unit.span(n)[0]) + 1 for n in nodes}
            yield {
                "kind": "sid-word",
                "write": ordinal,
                "shape": f"{word.name}/{part}/{reason}",
                "reason": reason,
                "word": word.name,
                "bits": word.bits,
                "part": part,
                "shift": word.shift if high else 0,
                "part_bits": word.bits - word.shift if high else word.shift,
                "line": line,
                "function": name,
                "inputs": sorted(inputs - {line}),
                "operations": 1,
                "detail": cflow.norm(unit.src(call)),
            }


def _key(node):
    """Storage declaration of a scalar or direct array, excluding computed pointers."""
    node = cflow.strip(node)
    if node["kind"] == "ArraySubscriptExpr":
        node = cflow.strip(node["inner"][0])
    return node.get("referencedDecl", {}).get("id")


def _links(unit):
    """Reverse value edges through assignments, direct arguments and function returns."""
    links = defaultdict(list)
    for name in unit.fns:
        for node, _ in costs.walk(unit.body(name)):
            kind = node.get("kind")
            inner = node.get("inner", ())
            if kind == "VarDecl" and inner:
                links[node["id"]].append(inner[-1])
            elif node.get("opcode") == "=" and (key := _key(inner[0])):
                links[key].append(inner[1])
            elif kind == "ReturnStmt" and inner:
                links[name].append(inner[0])
            elif kind == "CallExpr" and (fn := costs.callee(node)) in unit.fns:
                for param, arg in zip(unit.params(fn), inner[1:]):
                    links[param["id"]].append(arg)
    return links


def roles(unit, defs):
    """May-flow roles by individual subscript site. Stop at address and control operands."""
    links = _links(unit)
    result = defaultdict(set)
    form = geometry.affine(defs)
    pending = [
        (v, w, h)
        for name in unit.fns
        for _, _, v, w, h in _writes(unit.body(name), form)
    ]
    seen = set()
    while pending:
        node, word, high = pending.pop()
        node = cflow.strip(node)
        key = (node["id"], word, high)
        if key in seen:
            continue
        seen.add(key)
        if node["kind"] == "ArraySubscriptExpr":
            result[node["id"]].add((word, high))
        ref = costs.callee(node) if node["kind"] == "CallExpr" else _key(node)
        children = links.get(ref, ())
        if node["kind"] == "ConditionalOperator":
            children = node["inner"][1:]
        elif node.get("opcode") in {"+", "-", "&", "|", "^", "~"}:
            children = node["inner"]
        pending.extend((c, word, high) for c in children)
    return result
