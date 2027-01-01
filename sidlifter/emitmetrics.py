"""Instruction evidence for quality reports, from the actual C and emitter line maps."""

import networkx as nx
from llvm_irbridge.ir import quoted
from tree_sitter import Query, QueryCursor

from sidlifter.csyntax import C, HEX, PARSER, field, text

_FUNCTIONS = Query(C, "(function_definition) @fn")
_CONTROL = Query(
    C, "(goto_statement) @goto (labeled_statement) @label (switch_statement) @switch"
)


def pc_of(name):
    """The address a location named ``0x1234`` gives, else None."""
    digits = name.removeprefix("0x")
    return (
        int(digits, 16) if digits not in ("", name) and HEX.issuperset(digits) else None
    )


def _marks(location):
    """Yield a location's quoted names, parentheses and each ``at`` of a callsite."""
    at = 0
    while at < len(location):
        name = location.find('"', at)
        name = len(location) if name < 0 else name
        code = location[at:name].replace("(", " ( ").replace(")", " ) ")
        yield from (word for word in code.split() if word in ("(", ")", "at"))
        if name == len(location):
            return
        at = quoted(location, name)
        yield location[name:at]


def _instruction_sites(location):
    """Read fused instructions, skipping each callsite's caller subtree."""
    depth, skip = 0, None
    for token in _marks(location):
        if token == "(":
            depth += 1
        elif token == ")":
            if skip == depth:
                skip = None
            depth -= 1
        elif skip is None:
            if token == "at":
                skip = depth
            elif (pc := pc_of(token[1:-1])) is not None:
                yield pc


def origins(mapping):
    """Map a line to all originating PCs, excluding the caller of a callsite location."""
    return {
        int(line): {pc for loc in values for pc in _instruction_sites(loc)}
        for line, values in mapping.items()
    }


def _only(values):
    return next(iter(values)) if len(values) == 1 else None


def _controls(fn, lines):
    """Keep unmapped control statements distinct by line and label."""
    found = QueryCursor(_CONTROL).captures(fn)
    targets = {text(field(n, "label")): n for n in found.get("label", ())}
    records = []
    for node in found.get("goto", ()):
        label = text(field(node, "label"))
        at = node.start_point.row + 1
        dest = targets[label].start_point.row + 1
        records.append(
            (at, label, _only(lines.get(at, ())), _only(lines.get(dest, ())))
        )
    switches = sorted(n.start_point.row + 1 for n in found.get("switch", ()))
    return {"transfers": sorted(records), "switch_lines": switches}


def _functions(code):
    root = PARSER.parse(code.encode()).root_node
    for fn in QueryCursor(_FUNCTIONS).captures(root).get("fn", ()):
        decl = field(fn, "declarator")
        while field(decl, "declarator"):
            decl = field(decl, "declarator")
        yield text(decl), fn


def spans(code):
    """Inclusive line numbers of each C function definition."""
    return {
        name: (fn.start_point.row + 1, fn.end_point.row + 1)
        for name, fn in _functions(code)
    }


def _owners(info):
    return {
        symbol: meta
        for name, meta in info["provenance"]["functions"].items()
        for symbol in (name, *meta.get("pieces", ()))
    }


def annotate(code, info):
    """Attach emitted PCs and control statements to each mapped function."""
    functions = _owners(info)
    units = {None: code} if isinstance(code, str) else code
    for name, mapping in info["source_maps"].items():
        lines = origins(mapping)
        for symbol, fn in _functions(units[name]):
            if symbol in functions:
                span = range(fn.start_point.row + 1, fn.end_point.row + 2)
                meta = functions[symbol]
                pcs = {pc for n in span for pc in lines.get(n, ())}
                meta["pcs"] = sorted(pcs.union(meta.get("pcs", ())))
                for key, sites in _controls(fn, lines).items():
                    meta.setdefault(key, []).extend(sites)


_SHAPES = Query(
    C,
    """
    (if_statement condition: (_) @condition)
    (conditional_expression condition: (_) @condition)
    [(while_statement) (for_statement) (do_statement)] @loop
    (switch_statement) @switch
    (call_expression function:(identifier) @callee)
""",
)


def _backedges(info):
    """Natural loop edges in the certified instruction graph."""
    graph = nx.DiGraph()
    graph.add_edges_from(info.get("paths", {}).get("edges", ()))
    if info.get("entry") not in graph:
        return {}
    parent = nx.immediate_dominators(graph, info["entry"])
    children = nx.DiGraph((p, v) for v, p in parent.items() if v != p)
    starts, ends = {}, {}
    children.add_node(info["entry"])
    for i, (_, dst, kind) in enumerate(nx.dfs_labeled_edges(children, info["entry"])):
        if kind == "forward":
            starts[dst] = i
        elif kind == "reverse":
            ends[dst] = i
    return {
        a: b
        for a, b in graph.edges
        if a in starts and b in starts and starts[b] <= starts[a] <= ends[b]
    }


def _multi_entry(info):
    """Return each irreducible component's internal edges to its entry vertices."""
    graph = nx.DiGraph()
    graph.add_edges_from(info.get("paths", {}).get("edges", ()))
    edges = []
    for component in nx.strongly_connected_components(graph):
        entries = {
            v for v in component if any(p not in component for p in graph.pred[v])
        }
        if len(entries) > 1:
            edges.append(
                (
                    entries,
                    [(u, v) for v in entries for u in graph.pred[v] if u in component],
                )
            )
    return edges


def _loop_lines(code, lines, info):
    """Charge an outlined iteration's operations to its call, excluding inner loops."""
    result = dict(lines)
    pieces = {
        p for f in info["provenance"]["functions"].values() for p in f.get("pieces", ())
    }
    bodies = {}
    graph = nx.DiGraph()
    graph.add_nodes_from(pieces)
    for name, fn in _functions(code):
        if name not in pieces:
            continue
        span = set(range(fn.start_point.row + 1, fn.end_point.row + 2))
        for loop in QueryCursor(_SHAPES).captures(fn).get("loop", ()):
            span.difference_update(
                range(loop.start_point.row + 1, loop.end_point.row + 2)
            )
        bodies[name] = {pc for n in span for pc in lines.get(n, ())}
        for node in QueryCursor(_SHAPES).captures(fn).get("callee", ()):
            if node.start_point.row + 1 in span and text(node) in pieces:
                graph.add_edge(name, text(node))
    for name in reversed(list(nx.topological_sort(graph))):
        for child in graph[name]:
            bodies[name].update(bodies.get(child, ()))
    for node in (
        QueryCursor(_SHAPES)
        .captures(PARSER.parse(code.encode()).root_node)
        .get("callee", ())
    ):
        if (name := text(node)) in bodies:
            n = node.start_point.row + 1
            result[n] = result.get(n, set()) | bodies[name]
    return result


def _disambiguate(candidates, direct_lines, span, before_latch):
    """Prefer a closing branch, then a unique directly attributed header."""
    closed = {
        head
        for pc in direct_lines.get(min(span), ())
        for head in before_latch.get(pc, ())
    }
    if closed & candidates:
        return closed & candidates
    direct = {
        pc for n in span if len(row := direct_lines.get(n, ())) == 1 for pc in row
    }
    return candidates & direct or candidates


def _loop_heads(nodes, lines, info, direct_lines):
    """Match a C loop's own body to the header or latch of one certified cycle."""
    edges = _backedges(info)
    multiple = _multi_entry(info)
    before_latch = {}
    for start, latch in info.get("paths", {}).get("edges", ()):
        if latch in edges:
            before_latch.setdefault(start, set()).add(edges[latch])
    covered, heads = set(), set()
    for node in sorted(nodes, key=lambda n: n.end_byte - n.start_byte):
        if node.type == "do_statement" and text(field(node, "condition")) == "(0)":
            continue
        span = set(range(node.start_point.row + 1, node.end_point.row + 2))
        order = {
            pc: line
            for line in sorted(span - covered, reverse=True)
            for pc in lines.get(line, ())
        }
        last = {
            pc: line for line in sorted(span - covered) for pc in lines.get(line, ())
        }
        pcs = order.keys()
        covered.update(span)
        candidates = {b for a, b in edges.items() if a in pcs or b in pcs}
        if len(candidates) > 1:
            candidates = _disambiguate(candidates, direct_lines, span, before_latch)
        for entries, internal in multiple:
            if entries <= pcs and any(
                a in pcs and order[b] < last[a] for a, b in internal
            ):
                heads.update(entries)
        if not edges and not multiple:
            candidates = lines.get(node.start_point.row + 1, ())
        if (pc := _only(candidates)) is not None:
            heads.add(pc)
    return sorted(heads)


def _switches(nodes, lines, info):
    """Expand a folded dispatch only through proven corresponding instruction rows."""
    owners = _owners(info)
    switches = set()
    dispatch = set(map(int, info.get("jumps", {})))
    for node in nodes:
        pcs = lines.get(node.start_point.row + 1, set())
        pc = _only(pcs & dispatch or pcs)
        if pc is None:
            continue
        switches.add(pc)
        while node and node.type != "function_definition":
            node = node.parent
        if node:
            name = text(field(field(node, "declarator"), "declarator"))
            rows = owners.get(name, {}).get("copy_pcs", {})
            switches.update(q for q in rows.get(pc, rows.get(str(pc), ())) if q)
    return sorted(switches)


def allocated(info, address):
    """Is this machine byte represented by an actual storage element?"""
    return any(contains(info, key, address) for key in info["memory"])


def contains(info, key, address):
    """Does this storage object have an element for this byte?"""
    low, high = info["memory"][key]
    windows = info.get("windows", {}).get(key)
    return (
        low <= address <= high
        and (not windows or any(a <= address <= b for a, b in windows.values()))
        and (address - low) % info.get("strides", {}).get(key, 1) == 0
        and (key not in info.get("indices", {}) or address in info["indices"][key])
        and not any(a <= address <= b for a, b in info.get("padding", {}).get(key, ()))
    )


def control_evidence(code, info):
    """Map actual control statements to their lines' instruction origins.

    A call or loop head needs one unambiguous source PC. Keep all operands of a
    condition together, including expressions inlined on the same line.
    """
    mapping = info["source_maps"]
    lines = origins(mapping.get(None, mapping.get("None", {})))
    direct = origins(
        {k: locs[-1:] for k, locs in mapping.get(None, mapping.get("None", {})).items()}
    )
    loop_lines = _loop_lines(code, lines, info)
    functions = info["provenance"]["functions"]
    found = QueryCursor(_SHAPES).captures(PARSER.parse(code.encode()).root_node)
    calls = {name: set() for name in functions}

    def head(node):
        return _only(lines.get(node.start_point.row + 1, ()))

    for node in found.get("callee", ()):
        name = text(node)
        if name in calls:
            calls[name].update(map(tuple, functions[name].get("calls", ())))
            if (pc := head(node)) is not None:
                calls[name].add((pc, functions[name]["entry"]))

    def instructions(node):
        span = range(node.start_point.row + 1, node.end_point.row + 2)
        return sorted({pc for n in span for pc in lines.get(n, ())})

    return {
        "functions": {
            name: meta | {"calls": sorted(calls[name])}
            for name, meta in functions.items()
        },
        "conditions": sorted(instructions(n) for n in found.get("condition", ())),
        "loops": _loop_heads(found.get("loop", ()), loop_lines, info, direct),
        "switches": _switches(found.get("switch", ()), lines, info),
        "gotos": sorted(
            {
                (a, b)
                for meta in functions.values()
                for _, _, a, b in meta.get("transfers", ())
                if a is not None and b is not None
            }
        ),
    }


_TRAP = Query(
    C,
    "(call_expression function:(identifier) @fn arguments:(argument_list (number_literal) @index))",
)


def trap_sites(code, info):
    """Attach proven untaken edges only to their literal trap calls."""
    traps = info.get("traps", {})
    owners = _owners(info)
    for name, fn in _functions(code):
        if name not in owners:
            continue
        lines = {}
        for _, nodes in QueryCursor(_TRAP).matches(fn):
            if text(nodes["fn"][0]) != "trap":
                continue
            index = nodes["index"][0]
            number = str(int(text(index).rstrip("uUlL"), 0))
            lines.setdefault(number, []).append(index.start_point.row + 1)
        for number, at in lines.items():
            edge = traps.get(number)
            if not edge or edge[0] != "unrun" or edge[2] is None:
                continue
            reason, target, source = edge
            yield {
                "construct": "deopt",
                "function": name,
                "lines": sorted(at),
                "c": f"trap({number})",
                "rule": reason,
                "from": "facts",
                "pcs": [target],
                "edge": [source, target],
                "addrs": [],
                "facts": [{"kind": "edge", "pc": source, "to": target}],
            }
