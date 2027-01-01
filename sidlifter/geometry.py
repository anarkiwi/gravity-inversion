"""Find affine table views through immutable temporaries in the generated C.

These are candidates for layout analysis. Narrowing and index bounds must be
checked against the certified address sets before changing storage.
"""

from collections import defaultdict
from functools import cache

from sidlifter import cflow
from sidlifter.costs import walk


def _combine(op, left, right):
    """Combine (declaration id, scale, offset) forms with one free index."""
    i, a, b = left
    j, c, d = right
    if op == "*":
        if not i:
            return j, b * c, b * d
        if not j:
            return i, a * d, b * d
    elif op in ("+", "-") and (not i or not j or i == j):
        sign = 1 if op == "+" else -1
        return i or j, a + sign * c, b + sign * d
    elif op == "<<" and not j and 0 <= d < 16:
        return i, a << d, b << d
    return None


def affine(definitions):
    """Use a non-affine initializer as an opaque index."""

    @cache
    def lookup(key):
        return (form(definitions[key]) if key in definitions else None) or (key, 1, 0)

    def form(node):
        value = cflow.constant(node)
        if value is not None:
            return None, 0, value
        node = cflow.strip(node)
        if node.get("kind") == "DeclRefExpr":
            return lookup(node["referencedDecl"]["id"])
        if node.get("kind") == "BinaryOperator":
            left, right = map(form, node["inner"])
            if left and right:
                return _combine(node["opcode"], left, right)
        return None

    return form


def _accesses(unit, form):
    for name in unit.fns:
        for node, _ in walk(unit.body(name)):
            if node.get("kind") == "ArraySubscriptExpr":
                base, index = node["inner"]
                array = unit.src(base).strip("() ")
                if array.isidentifier():
                    yield name, array, form(index), node


def findings(unit, definitions):
    """Collect fields by base, shared index declaration and signed stride."""
    views = defaultdict(set)
    groups = defaultdict(list)
    for name, base, expr, node in _accesses(unit, affine(definitions)):
        if expr:
            index, scale, offset = expr
            if not scale:
                continue
            views[base].add(scale)
            if abs(scale) > 1:
                groups[name, base, index, scale].append((offset, node))
        else:
            views[base].add(None)
    for (name, base, _, scale), sites in groups.items():
        offsets = sorted({off for off, _ in sites})
        fields = sorted({off % abs(scale) for off in offsets})
        mixed = len(views[base]) > 1
        shape = f"stride={scale} fields={fields} mixed={mixed}"
        yield {
            "kind": "stride",
            "shape": shape,
            "function": name,
            "line": unit.text.count("\n", 0, unit.span(sites[0][1])[0]) + 1,
            "detail": f"{base} {shape}",
            "operations": len(sites),
            "base": base,
            "stride": scale,
            "offsets": offsets,
            "mixed": mixed,
        }
