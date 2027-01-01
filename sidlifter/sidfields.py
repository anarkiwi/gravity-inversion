"""Bit provenance for packed SID registers at the generated write sites."""

from pysidtracker import registers

from sidlifter import (
    cflow,
    geometry,
    sidwidth,
)

# Fields in order from the least significant bit.
FIELDS = {
    registers.AD: (("decay", 4), ("attack", 4)),
    registers.SR: (("release", 4), ("sustain", 4)),
    registers.CTRL: (
        ("gate", 1),
        ("sync", 1),
        ("ring", 1),
        ("test", 1),
        ("waveform", 4),
    ),
    registers.RES_FILT: (("routing", 4), ("resonance", 4)),
    registers.MODE_VOL: (("volume", 4), ("filter-mode", 3), ("mute-voice-3", 1)),
}


def _combine(op, a, b, node):
    if isinstance(a, int) and isinstance(b, int):
        return {"&": a & b, "|": a | b, "^": a ^ b}[op]
    if isinstance(b, int):
        a, b = b, a
    if op == "&" and a == 0 or op == "|" and a == 1:
        return a
    if isinstance(a, int) and (op != "^" or not a):
        return b
    return node


def _trace(defs):
    memo = {}

    def bits(node):
        key = node["id"]
        if key not in memo:
            memo[key] = evaluate(node)
        return memo[key]

    def evaluate(node):
        if (value := cflow.constant(node)) is not None:
            return tuple((value >> i) & 1 for i in range(8))
        if node.get("castKind") == "IntegralToBoolean" or node.get("opcode") in (
            "!",
            "==",
            "!=",
            "<",
            "<=",
            ">",
            ">=",
            "&&",
            "||",
        ):
            return (node,) + (0,) * 7
        if node["kind"] in cflow.WRAPS:
            return bits(node["inner"][0])
        ref = node.get("referencedDecl", {}).get("id")
        if ref in defs:
            return bits(defs[ref])
        return operation(node)

    def operation(node):
        op = node.get("opcode")
        if node["kind"] == "BinaryOperator" and op in ("&", "|", "^"):
            left, right = map(bits, node["inner"])
            return tuple(_combine(op, a, b, node) for a, b in zip(left, right))
        if op in ("<<", ">>"):
            src, amount = node["inner"]
            shift = cflow.constant(amount)
            if shift is not None and 0 <= shift < 8:
                if op == "<<":
                    return (0,) * shift + bits(src)[: 8 - shift]
                return bits(src)[shift:] + (node,) * shift
        return (node,) * 8

    return bits


def _describe(unit, lane):
    sources = {n["id"]: n for n in lane if isinstance(n, dict)}
    evidence = {"sources": [cflow.norm(unit.src(n)) for n in sources.values()]}
    if not sources:
        evidence["value"] = sum(bit << i for i, bit in enumerate(lane))
        return "constant", evidence
    if any(n.get("opcode") in ("+", "-", "*") for n in sources.values()):
        return "arithmetic", evidence
    if len(sources) > 1 or any(isinstance(n, int) for n in lane):
        return "mixed", evidence
    node = next(iter(sources.values()))
    return {
        "ArraySubscriptExpr": "table-read",
        "DeclRefExpr": "scalar",
    }.get(node["kind"], "expression"), evidence


def findings(unit, defs):
    """Trace the bits reaching each field independently through immutable locals."""
    form = geometry.affine(defs)
    trace = _trace(defs)
    for name in unit.fns:
        for ordinal, call, value, offset in sidwidth.writes(unit.body(name), form):
            shift = 0
            for field, width in FIELDS.get(offset, ()):
                lane = trace(value)[shift : shift + width]
                reason, evidence = _describe(unit, lane)
                line = unit.text.count("\n", 0, unit.span(call)[0]) + 1
                inputs = {
                    unit.text.count("\n", 0, unit.span(n)[0]) + 1
                    for n in lane
                    if isinstance(n, dict)
                }
                yield {
                    "kind": "sid-field",
                    "write": ordinal,
                    "shape": f"{field}/{reason}",
                    "field": field,
                    "reason": reason,
                    "bits": width,
                    "shift": shift,
                    "function": name,
                    "line": line,
                    "inputs": sorted(inputs - {line}),
                    "operations": 1,
                    "detail": cflow.norm(unit.src(call)),
                    **evidence,
                }
                shift += width
