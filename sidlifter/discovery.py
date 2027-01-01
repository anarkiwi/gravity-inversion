"""Discover recurring computations and layout opportunities in lift snapshots."""

import argparse
from collections import ChainMap, Counter, defaultdict
import hashlib
from itertools import chain
from math import fsum
from bisect import bisect_right
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from tqdm import tqdm

from sidlifter import (
    accessors,
    cflow,
    costs,
    emitmetrics,
    geometry,
    lifttriage,
    memorysites,
    stages,
    sidwidth,
    sidfields,
    why,
    wordreads,
)
from sidlifter.constructs import ROOT

COMPARE = {"<", ">", "<=", ">=", "==", "!="}
NOISE = ("ParenExpr", "ConstantExpr")
SINKS = {
    "IfStmt": "branch",
    "ConditionalOperator": "branch",
    "WhileStmt": "branch",
    "SwitchStmt": "branch",
    "ReturnStmt": "return",
}


def definitions(unit):
    """Initializers with a single definition, excluding address-taken locals."""
    result, changed = {}, set()
    for name in unit.fns:
        for node, _ in costs.walk(unit.body(name)):
            inner = node.get("inner")
            if (
                node.get("kind") == "VarDecl"
                and inner
                and node["id"] not in costs.refs(inner[-1])
            ):
                result[node["id"]] = inner[-1]
            elif node.get("kind") == "UnaryOperator" and node["opcode"] == "&":
                changed.update(costs.refs(node))
            else:
                changed.add(cflow.target(node))
    return {k: v for k, v in result.items() if k not in changed}


def _previous(body):
    """Look through an immediately preceding scalar assignment in the same block."""
    for block, _ in costs.walk(body):
        if block.get("kind") == "CompoundStmt":
            items = block.get("inner", ())
            for prev, stmt in zip(items, items[1:]):
                key = cflow.target(prev)
                if (
                    key
                    and prev.get("opcode") == "="
                    and stmt.get("opcode") == "="
                    and key not in costs.refs(prev["inner"][1])
                ):
                    yield cflow.strip(stmt["inner"][1])["id"], {key: prev["inner"][1]}


def sinks(body, defs):
    """Roots of observable computations, including address generation."""
    prev = dict(_previous(body))
    for node, _ in costs.walk(body):
        kind = node.get("kind")
        inner = node.get("inner", ())
        if node.get("opcode") in ("&&", "||") and compound(
            node, ChainMap(prev.get(node["id"], {}), defs)
        ):
            yield "compound-carry-candidate", node
        if kind in SINKS and inner:
            yield SINKS[kind], inner[0]
        elif kind == "DoStmt":
            yield "branch", inner[-1]
        elif kind == "ArraySubscriptExpr":
            yield "index", inner[1]
        elif node.get("opcode") == "=":
            yield "store", inner[1]
        elif kind == "CallExpr":
            for arg in inner[1:]:
                yield "argument", arg


def width(node):
    """Keep narrowing and signedness in the shape."""
    ty = cflow.ctype(node)
    return ("i" if ty[1] else "u") + str(ty[0]) if ty else "object"


def _resolve(node, defs):
    """Follow local copies through conversions for structural comparison only."""
    node = cflow.strip(node)
    seen = set()
    while (ref := node.get("referencedDecl", {}).get("id")) in defs and ref not in seen:
        seen.add(ref)
        node = cflow.strip(defs[ref])
    return node


def _key(node):
    """Distinguish operands by identity and value within one computation."""
    node = cflow.strip(node)
    if "referencedDecl" in node:
        return node["referencedDecl"]["id"]
    if node.get("kind") == "IntegerLiteral":
        return int(node["value"])
    if node.get("opcode") == "+":
        return tuple(_key(n) for n in node["inner"])
    return node["id"]


def _less(test, invert):
    """Operands of a strict comparison with the selected polarity."""
    op = test.get("opcode")
    if op == (">=" if invert else "<"):
        return test["inner"]
    if op == ("<=" if invert else ">"):
        return test["inner"][::-1]
    return ()


def _overflow(test, partial, defs, invert):
    """Does test check the partial sum against its addend or the addend's limit?"""
    add = _resolve(partial, defs)
    if add.get("opcode") != "+":
        return False
    terms = [_key(t) for t in add["inner"]]
    pair = _less(test, invert)
    if pair and _key(pair[0]) == _key(partial) and _key(pair[1]) in terms:
        return True
    for inclusive in (False, True):
        pair = _less(test, invert != inclusive)
        if pair:
            limit, x = map(_key, pair[::-1] if inclusive else pair)
            if (
                isinstance(limit, int)
                and x in terms
                and terms[1 - terms.index(x)] == 255 + inclusive - limit
            ):
                return True
    return False


def compound(node, defs):
    """Identify linked wrap tests, including a constant-folded first test."""
    a, b = node["inner"]
    invert = node["opcode"] == "&&"
    for first, second in ((a, b), (b, a)):
        pair = _less(_resolve(second, defs), invert)
        if pair:
            total, part = pair
            add = _resolve(total, defs)
            if (
                add.get("opcode") == "+"
                and _key(part) in [_key(t) for t in add["inner"]]
                and _overflow(_resolve(first, defs), part, defs, invert)
            ):
                return True
    return False


class Slice:
    """A numbered, typed DAG. Shared definitions contribute once per sink."""

    def __init__(self, defs):
        self.defs = defs
        self.graph = []
        self.ids = {}
        self.locals = {}
        self.constants = {}
        self.ops = []

    def visit(self, node):
        """Return a local value number, retaining identity without variable names."""
        node = cflow.strip(node, NOISE)
        kind = node["kind"]
        children = node.get("inner", ())
        if kind == "ImplicitCastExpr" and width(node) == width(children[0]):
            return self.visit(children[0])
        ref = node.get("referencedDecl", {}).get("id")
        key = ref or node["id"]
        if key in self.ids:
            return self.ids[key]
        if ref in self.defs:
            self.locals[ref] = node["referencedDecl"]["name"]
            self.ids[key] = self.visit(self.defs[ref])
            return self.ids[key]
        op = node.get("opcode", kind)
        if kind == "IntegerLiteral":
            op = "constant" + str(
                self.constants.setdefault(node["value"], len(self.constants))
            )
        if kind == "ArraySubscriptExpr":
            # The base can expand to the whole backing image via a header macro.
            children = children[1:]
        args = tuple(self.visit(child) for child in children if child.get("kind"))
        if "opcode" in node or kind in (
            "ConditionalOperator",
            "ArraySubscriptExpr",
            "CallExpr",
        ):
            self.ops.append(op)
        self.ids[key] = len(self.graph)
        self.graph.append((op, width(node), args))
        return self.ids[key]

    def family(self):
        """Advisory classifications of data flow, independent of C spelling."""
        ops = set(self.ops)
        if "+" in ops and ops & COMPARE:
            return "comparison-arithmetic"
        if {"|", "<<"} <= ops:
            return "packed-value"
        return "expression"


def expressions(unit, defs):
    """One finding per nontrivial sink, retaining unclassified shapes."""
    starts = [idx for idx, char in enumerate(unit.text) if char == "\n"]

    def line(node):
        return bisect_right(starts, unit.span(node)[0]) + 1

    for name in unit.fns:
        for sink, root in sinks(unit.body(name), defs):
            graph = Slice(defs)
            graph.visit(root)
            if len(graph.ops) < 2:
                continue
            yield {
                "function": name,
                "line": line(root),
                "inputs": sorted({line(defs[key]) for key in graph.locals}),
                "kind": sink if sink == "compound-carry-candidate" else graph.family(),
                "shape": json.dumps([sink, graph.graph], separators=(",", ":")),
                "sink": sink,
                "operations": len(graph.ops),
                "temporaries": list(graph.locals.values()),
                "detail": cflow.norm(unit.src(root)),
            }


def _provenance(path):
    pcs = defaultdict(set)
    meta = (
        path.parent / stages.INFO
        if path.name == stages.C
        else path.with_suffix(".info.json")
    )
    info = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
    pcs.update(emitmetrics.origins(info.get("source_maps", {}).get("None", {})))
    prov = info.get("provenance", {})
    functions = prov.get("functions", {})
    sidecar = (
        path.parent / stages.PROV
        if path.name == stages.C
        else path.with_suffix(".prov.json")
    )
    records = (
        json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else prov
    )
    reads, rows = {}, info.get("rows", {})
    for record in records.get("constructs", ()):
        for line in record["lines"]:
            pcs[line].update(record.get("pcs", ()))
            if record.get("construct") == "table-read":
                name = record["c"]
                name = rows[name]["array"] if name in rows else name
                reads[line, record["column"], name] = record["pcs"]
    return info, functions, pcs, reads


def _loads(c, info, reads):
    """``{(line, column, array) in bytes: (PCs, (line, column) in c)}`` of the table reads
    ``reads`` places in ``c``."""
    if not (moved := accessors.places(c, info)):
        return {key: (pcs, key[:2]) for key, pcs in reads.items()}
    return {
        key: (reads[*at, key[2]], at)
        for key, at in moved.items()
        if (*at, key[2]) in reads
    }


def _read_evidence(row, loads, reader):
    if "columns" in row:
        row["load_pcs"] = [
            loads.get(key, ([], None))[0]
            for key in zip(row["inputs"], row["columns"], row["arrays"])
        ]
        if reader and (ranges := list(lifttriage.spans(row))):
            row["ranges"] = [reader(*interval) for interval in ranges]


def scan(path):
    """Read a stages.py lift or a standalone generated C/header pair."""
    header = path.with_suffix(".h")
    defs, initial = (
        cflow.parse_header(header.read_text()) if header.exists() else ({}, {})
    )
    info, functions, pcs, reads = _provenance(path)
    c = path.read_text(encoding="utf-8")
    loads = _loads(c, info, reads)
    with TemporaryDirectory() as tmp:
        copy = accessors.copy_bytes(path, tmp, info)
        tree = costs.ast(copy, [path.parent, ROOT / "sidlifter" / "c64"])
    unit = cflow.Unit(accessors.bytewise(c, info), tree, cflow.regions(defs))
    values = definitions(unit)
    facts = path.parent / stages.FACTS
    reader = (
        lifttriage.range_reader(facts)
        if path.name == stages.C and facts.exists()
        else None
    )
    for row in chain(
        expressions(unit, values),
        memorysites.findings(unit, loads, path, info),
        geometry.findings(unit, values),
        wordreads.findings(unit, values, defs, info, initial),
        sidwidth.findings(unit, values),
        sidfields.findings(unit, values),
    ):
        _read_evidence(row, loads, reader)
        if "write" in row and row["function"] == "cgen_init":
            row["shape"] = "init/" + row["shape"]
            row["init"] = True
        candidate = set().union(
            *(pcs[n] for n in (row["line"], *row.get("inputs", ())))
        )
        owner = why.owner(functions, row["function"])
        if owner:
            candidate.intersection_update(functions[owner]["pcs"])
        yield dict(row, pcs=sorted(candidate))


def group(paths, players=None):
    """Rank independent occurrences by breadth and total operations exposed."""
    groups = defaultdict(list)
    for path in tqdm(paths, desc="discovery", unit="lift"):
        target = path.parent.name if path.name == "lift.c" else path.stem
        for row in scan(path):
            signature = row.pop("shape")
            groups[row["kind"], signature].append(
                dict(row, target=target, path=str(path))
            )
    return rank(groups, players)


def rank(groups, players=None):
    """Give each represented playroutine one unit of weight across its lifts."""
    populations = Counter(players.values()) if players else {}
    results = []
    for (kind, shape), rows in groups.items():
        rows.sort(key=lambda r: r["target"])
        key = hashlib.sha256((kind + "\n" + shape).encode()).hexdigest()
        targets = {r["target"] for r in rows}
        breadth = len(targets)
        work = sum(r["operations"] for r in rows)
        if players:
            breadth = fsum(1 / populations[players[t]] for t in sorted(targets))
            work = fsum(
                r["operations"] / populations[players[r["target"]]] for r in rows
            )
        results.append(
            {
                "id": key,
                "kind": kind,
                "shape": shape,
                "sites": rows,
                "targets": len(targets),
                "breadth": breadth,
                "work": work,
                "operations": sum(r["operations"] for r in rows),
            }
        )
    # For each family, retain every trade-off between breadth and work.
    best = {}
    ordered = sorted(results, key=lambda r: (-r["breadth"], -r["work"], r["id"]))
    for row in ordered:
        kind = row["kind"]
        point = row["work"], row["breadth"]
        row["frontier"] = (
            kind not in best or point[0] > best[kind][0] or point == best[kind]
        )
        if row["frontier"]:
            best[kind] = point
    return sorted(ordered, key=lambda r: (not r["frontier"], -r["work"]))


def compare(old, new, targets=None):
    """Match by structural identity per target across source and local renumbering."""

    def counts(rows):
        return Counter(
            (r["kind"], r["id"], site["target"])
            for r in rows
            for site in r["sites"]
            if targets is None or site["target"] in targets
        )

    a, b = counts(old), counts(new)
    return [
        {"kind": k, "id": i, "target": t, "before": a[k, i, t], "after": b[k, i, t]}
        for k, i, t in sorted(a.keys() | b.keys())
        if a[k, i, t] != b[k, i, t]
    ]


def main(argv=None):
    """Print each family's leading findings and optionally write all evidence."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs", nargs="+", type=Path)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--limit", type=int, default=3, help="examples per family")
    ap.add_argument("--against", type=Path)
    ap.add_argument("--expect", help="require a shape id for reduction")
    args = ap.parse_args(argv)
    rows = group([p / "lift.c" if p.is_dir() else p for p in args.inputs])
    if args.against:
        old = json.loads(args.against.read_text())
        delta = compare(old, rows)
        if args.json:
            args.json.with_suffix(".delta.json").write_text(
                json.dumps(delta, indent=1) + "\n"
            )
        for report in (old, rows):
            counts = defaultdict(int)
            for r in report:
                counts[r["kind"]] += len(r["sites"])
            print(dict(sorted(counts.items())))
    if args.expect and not any(r["id"] == args.expect for r in rows):
        return 1
    if args.json:
        lifttriage.save(rows, args.json)
    seen = defaultdict(int)
    for row in rows:
        kind = row["kind"]
        seen[kind] += 1
        if seen[kind] <= args.limit:
            site = row["sites"][0]
            print(
                f'{kind} {row["targets"]} lifts {len(row["sites"])} sites '
                f'{site["path"]}:{site["line"]} {site["detail"]}'
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
