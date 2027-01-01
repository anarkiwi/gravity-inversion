"""Value flow of a translated SID player: how song bytes and state cells become SID writes.

Nodes are cells (by original address, voice index dropped), song spans read through a pointer
and SID registers; solid edges carry values, dashed ones addresses, dotted ones the branch
conditions a store or write runs under (docs/flowgraph.md).
"""

import argparse
import bisect
import functools
import json
import pathlib
import subprocess
import sys
import tempfile
from collections import Counter

import networkx as nx
from jennings.acme import read_symbol_list

from sidlifter import (
    eventlog,
    irflow,
    irmodule,
)

DRIVER = pathlib.Path(__file__).resolve().parent / "c64"
SID = range(0xD400, 0xD420)
RESIDUAL = {"rd", "oob_rd", "cgen_rd", "wr", "oob_wr", "codechk", "trap"}
STYLE = {
    "song": ("box", "lightyellow"),
    "cell": ("ellipse", None),
    "sid": ("box", "lightblue"),
}
LINE = {"address": "dashed", "control": "dotted", "value": "solid"}


def _name(key, origins, labels):
    g, off = key
    if g is None:
        return "mem"
    if off is None:
        return f"{g}[ptr]"
    if g not in origins:
        return f"{g}+{off}"
    origin = origins[g]
    if isinstance(origin, tuple):
        pos, origin = origin[max(0, bisect.bisect_right(origin, (off, 65536)) - 1)]
        off -= pos
    a = (origin + off) & 0xFFFF
    return labels.get(a, f"${a:04X}")


def reach(flow, entries):
    """The functions ``entries`` call, transitively, with themselves."""
    callees = {}
    for fn, _, callee, _, _ in flow.calls:
        callees.setdefault(fn, set()).add(callee)
    seen, todo = set(), list(entries)
    while todo:
        fn = todo.pop()
        if fn not in seen:
            seen.add(fn)
            todo += callees.get(fn, ())
    return seen


def units_of(c_paths, header=None):
    """``(C paths, header path)`` of a generated C file (its .h beside) or of translation units
    (a sequence of paths) including ``header``."""
    if isinstance(c_paths, (str, pathlib.PurePath)):
        c_paths = [pathlib.Path(c_paths)]
        header = header or c_paths[0].with_suffix(".h")
    return [pathlib.Path(c) for c in c_paths], pathlib.Path(header)


def graph(c_paths, labels=None, entries=None, split=False, header=None):
    """``(networkx.MultiDiGraph, summary)`` of the generated C at ``c_paths`` (:func:`units_of`):
    every store, read and ``io_write`` traced to the loads its value, address and branch
    conditions derive from;
    with ``entries`` only those of the functions they reach; ``split`` names a cell's def-use
    webs apart, all but the one the first entry's calls keep by ``cell@line``.
    """
    return project(*analyze(c_paths, header), labels, entries, split)


def analyze(c_paths, header=None):
    """Lower the translation units once for all graph views."""
    c_paths, header = units_of(c_paths, header)
    if len(c_paths) == 1 and c_paths[0].with_suffix(".h") == header:
        with tempfile.TemporaryDirectory() as tmp:
            text, _, _ = eventlog.unfolded(c_paths[0], pathlib.Path(tmp))
    else:
        text = irmodule.lower(
            c_paths, [header.parent, DRIVER], ["CGEN_HOST"], passes=True
        )
    return lowered(text, header.read_text(encoding="utf-8"))


def lowered(text, header):
    """Analyze pre-SROA IR, with symbol origins from the source header."""
    flow = irflow.Flow(irflow.sroa(text))
    origins = eventlog.origins(header)
    for block, runs in eventlog.block_views(header).items():
        if block in origins:
            origins[block] = tuple(sorted(({0: origins[block]} | runs).items()))
    return flow, origins


def project(
    flow, origins, labels=None, entries=None, split=False, *, sites=None
):  # pylint: disable=too-many-locals
    """Build a graph and summary, optionally indexing IR loads and effects by node name."""
    fns = reach(flow, entries) if entries else None
    webs = irflow.Webs(flow, entries[0]) if entries and split else None

    def record(ident, name):
        if sites is not None:
            sites[ident] = name

    def kept(fn):
        return fns is None or fn in fns

    stored = {k for k, _ in flow.stores}
    edges, residual, g, kinds = Counter(), Counter(), nx.MultiDiGraph(), {}

    def node(key, addr=frozenset(), ident=None):
        if key[1] is None:
            cells = sorted({read(d) for d in flow.loads(addr) if d in flow.reads})
            return f"{key[0]}[{','.join(cells)}]"
        name = _name(key, origins, labels or {})
        root = webs.web.get(ident) if webs else None
        if root is None or root == (key, irflow.KEPT):
            return name
        return f"{name}@{flow.where[root[1]][1][0]}" if root[0] == "st" else f"{name}@?"

    @functools.cache
    def read(d):
        name = node(*flow.reads[d][2:], ident=d)
        kinds.setdefault(name, "cell" if flow.reads[d][2] in stored else "song")
        return name

    def link(deps, dst, kind):
        for d in flow.loads(deps):
            if d in flow.reads:
                edges[read(d), dst, kind] += 1

    def gate(target, dst):
        for fn, deps in flow.control.get(target, {}).items():
            if kept(fn):
                link(deps, dst, "control")

    for ident, (fn, _, key, addr) in flow.reads.items():
        if not kept(fn):
            continue
        src = read(ident)
        record(ident, src)
        g.add_node(src, kind="cell" if key in stored else "song")
        link(addr, src, "address")
    for i, (key, val) in enumerate(flow.stores):
        if not kept(flow.where[i][0]):
            continue
        dst = node(key, ident=("st", i))
        record(("st", i), dst)
        g.add_node(dst, kind="cell")
        link(val, dst, "value")
        link(flow.where[i][2], dst, "address")
        gate(("st", i), dst)
    for j, (fn, _, callee, deps, base) in enumerate(flow.calls):
        if not kept(fn):
            continue
        if callee == "io_write" and deps:
            reg = f"SID+${base - SID.start:02X}" if base in SID else f"IO ${base:04X}"
            record(("io", j), reg)
            g.add_node(reg, kind="sid")
            link(deps[1], reg, "value")
            link(deps[0], reg, "address")
            gate(("io", j), reg)
        elif callee in RESIDUAL:
            residual[callee] += 1
    for (src, dst, kind), w in edges.items():
        g.add_edge(src, dst, kind=kind, weight=w)
    for n in g:
        g.nodes[n].setdefault("kind", kinds.get(n, "cell"))
    return g, {
        "nodes": Counter(k for _, k in g.nodes(data="kind")),
        "edges": Counter(k for _, _, k in g.edges(data="kind")),
        "residual_calls": dict(residual),
        "value_cycles": sorted(map(sorted, value_cycles(g)), key=len, reverse=True),
    }


def value_cycles(g):
    """The node sets of ``g``'s cycles of value edges (strongly connected components of two
    or more nodes)."""
    values = nx.DiGraph((u, v) for u, v, k in g.edges(data="kind") if k == "value")
    return [c for c in nx.strongly_connected_components(values) if len(c) > 1]


def dot(g):
    """Graphviz DOT text of ``g``."""
    cyclic = any(len(group) > 1 for group in nx.strongly_connected_components(g))
    layout = (
        "graph [layout=sfdp, overlap=false, splines=line];" if cyclic else "rankdir=LR;"
    )
    out = ["digraph flow {", layout, "node [fontsize=10];"]
    for n, kind in g.nodes(data="kind"):
        shape, fill = STYLE[kind]
        style = f', style=filled, fillcolor="{fill}"' if fill else ""
        out.append(f'"{n}" [shape={shape}{style}];')
    for u, v, d in g.edges(data=True):
        width = min(1 + d["weight"] / 4, 4)
        out.append(f'"{u}" -> "{v}" [style={LINE[d["kind"]]}, penwidth={width:.1f}];')
    return "\n".join(out + ["}"]) + "\n"


def render(src, text, *formats):
    """Write DOT ``text`` to the .dot path ``src`` and Graphviz's rendering of it beside, its
    suffix each of ``formats``."""
    src = pathlib.Path(src)
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(text, encoding="utf-8")
    for f in formats:
        subprocess.run(
            ["dot", f"-T{f}", "-o", src.with_suffix(f".{f}"), src], check=True
        )


def main(argv=None):
    """CLI: write OUT.dot, OUT.svg and OUT.json for a PSID."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psid")
    ap.add_argument("out", help="output path stem")
    ap.add_argument("--labels", help="ACME label file naming addresses")
    args = ap.parse_args(argv)
    from sidlifter import transliterate  # pylint: disable=import-outside-toplevel

    labels = {}
    if args.labels:
        text = pathlib.Path(args.labels).read_text(encoding="ascii")
        labels = {a: n for n, a in read_symbol_list(text).items() if a >= 0x100}
    with tempfile.TemporaryDirectory() as tmp:
        psid = pathlib.Path(args.psid).read_bytes()
        c, h, _ = transliterate.transliterate(psid, "gen.h")
        c_path = pathlib.Path(tmp) / "gen.c"
        c_path.write_text(c, encoding="utf-8")
        c_path.with_suffix(".h").write_text(h, encoding="utf-8")
        g, summary = graph(c_path, labels)
    out = pathlib.Path(args.out)
    render(out.with_suffix(".dot"), dot(g), "svg")
    out.with_suffix(".json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print({k: v for k, v in summary.items() if k != "value_cycles"})
    print("value cycles:", [len(c) for c in summary["value_cycles"]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
