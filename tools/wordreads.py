"""Trace byte assemblies in the emitted AST back to layout word evidence."""

from collections import Counter, defaultdict
from itertools import permutations
from darc_cyty.extents import stem

import cflow
import costs
import sidwidth
import pitchtables


def _source(node, defs):
    node = cflow.strip(node)
    while (ref := node.get("referencedDecl", {}).get("id")) in defs:
        node = cflow.strip(defs[ref])
    return node


def _pair(node, defs):
    """Two byte subscripts assembled into a little-endian word."""
    if node.get("opcode") not in ("|", "+"):
        return None
    a, b = node["inner"]
    for low, high in ((a, b), (b, a)):
        shift = _source(high, defs)
        if shift.get("opcode") != "<<" or cflow.constant(shift["inner"][1]) != 8:
            continue
        pair = (_source(low, defs), _source(shift["inner"][0], defs))
        if all(
            n.get("kind") == "ArraySubscriptExpr"
            and n["type"]
            .get("desugaredQualType", n["type"]["qualType"])
            .removeprefix("const ")
            == "unsigned char"
            for n in pair
        ):
            return pair
    return None


def _same_index(nodes):
    a, b = [cflow.strip(n["inner"][1]) for n in nodes]
    return a.get("kind") == "DeclRefExpr" and a.get("referencedDecl") == b.get(
        "referencedDecl"
    )


def _decision(layout, bases):
    """Locate the first missing layout fact for the observed low/high direction."""
    if not layout:
        return "missing-layout", {}
    if None in bases:
        return "missing-origins", {}
    for record in layout.get("types", ()):
        fields = {a: (end, tags) for a, end, tags in record["fields"]}
        if not all(base in fields for base in bases):
            continue
        return _pair_reason(record, fields, bases), {"type": record}
    return "no-shared-record", {}


def _pair_reason(record, fields, bases):
    """Apply the layout's half-tag exclusivity condition to its serialized fields."""
    if list(bases) in record["words"]:
        return "layout-word-emitted-as-bytes"
    if any(base in pair for pair in record["words"] for base in bases):
        return "different-word-pair"
    low, high = ({stem(t) for t in fields[base][1]} for base in bases)
    shared = {name for name, bit in low - {None} if not bit and (name, 1) in high}
    if not shared:
        return "no-common-half-tags"
    if all((name, 1) in low for name in shared):
        return "ambiguous-low-half"
    return "unresolved-sink-pair"


def _typed(views, body, roles, used):
    """Identify same-index SID value sources or paired fields of interleaved pitches."""
    unit = views.unit

    groups = defaultdict(lambda: ([], []))
    fields = defaultdict(dict)
    for node, _ in costs.walk(body):
        if (
            node.get("kind") != "ArraySubscriptExpr"
            or node["id"] in used
            or not unit.rvalue(node)
        ):
            continue
        expr = views.form(node["inner"][1])
        if not expr or not expr[1]:
            continue
        block = node
        while block["kind"] != "CompoundStmt":
            block = unit.parent[block["id"]]
        at = (block["id"], *expr[:2])
        if len(roles.get(node["id"], ())) == 1:
            ((word, high),) = roles[node["id"]]
            groups[at, word][high].append(node)
        if abs(expr[1]) > 1:
            fields[at, unit.src(node["inner"][0])][expr[2]] = node
    for (_, word), (low, high) in groups.items():
        if len(low) == len(high) == 1:
            used.update((low[0]["id"], high[0]["id"]))
            yield (low[0], high[0]), word
    for members in fields.values():
        lanes = [n for n in members.values() if n["id"] not in used]
        pairs = [p for p in permutations(lanes, 2) if views.pitch(p)]
        degree = Counter(n["id"] for pair in pairs for n in pair)
        for pair in pairs:
            if all(degree[n["id"]] == 1 for n in pair):
                yield pair, None


def _record(views, info, pair):
    unit, origins = views.unit, views.origins
    names = [unit.src(n["inner"][0]).strip("() ") for n in pair]
    bases = [origins.get(f"{table}_ORG") for table in names]
    if names[0] == names[1]:
        reason, evidence = "one-array", {}
    elif not _same_index(pair):
        reason, evidence = "different-index-expressions", {}
    else:
        reason, evidence = _decision(info.get("extents"), bases)
    if pitch := views.pitch(pair):
        evidence.update(pitch=pitch, word="frequency", bits=16)
    return {
        "shape": ("frequency/" if pitch else "") + reason,
        "reason": reason,
        "arrays": names,
        "bases": bases,
        "operations": 1,
        "inputs": [unit.text.count("\n", 0, unit.span(n)[0]) + 1 for n in pair],
        **evidence,
    }


def findings(unit, defs, origins, info, initial):
    """Separate explicit byte assemblies from pairs inferred by typed SID sinks."""
    helpers = {r["function"] for r in info.get("provenance", {}).get("field_words", ())}
    views = pitchtables.Views(unit, defs, origins, initial)
    roles = sidwidth.roles(unit, defs)
    for name in unit.fns:
        if name in helpers:
            continue
        body = unit.body(name)
        used = set()
        for node, _ in costs.walk(body):
            pair = _pair(node, defs)
            if pair:
                used.update(n["id"] for n in pair)
                yield dict(
                    _record(views, info, pair),
                    kind="split-word",
                    function=name,
                    line=unit.text.count("\n", 0, unit.span(node)[0]) + 1,
                    detail=cflow.norm(unit.src(node)),
                )
        for pair, word in _typed(views, body, roles, used):
            record = _record(views, info, pair)
            if word:
                record.update(word=word.name, bits=word.bits)
            yield dict(
                record,
                kind="sid-byte-pair",
                function=name,
                line=min(record["inputs"]),
                detail=" / ".join(cflow.norm(unit.src(n)) for n in pair),
            )
