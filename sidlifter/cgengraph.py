"""Dump the input graph of C functions holding given instructions.

``python -m sidlifter.cgengraph FILE.sid --pc 0x62EF ...`` lists each matching function's
MLIR blocks, first and last known instruction addresses, successors (* marks DFS
back edges), then the counts of gotos and loops in the emitted C.
"""

import argparse
from pathlib import Path
import sys
from unittest.mock import patch

import deity_informant_emitc as emitc
from deity_informant_emitc import ir
import networkx as nx
from tree_sitter import Query, QueryCursor

from sidlifter.csyntax import C, PARSER
from sidlifter.emitmetrics import pc_of
from sidlifter.transliterate import transliterate

CONTROL = Query(
    C, "(goto_statement) @goto [(while_statement) (do_statement) (for_statement)] @loop"
)


def dump(fn, want, verbose=False):
    """Print one function's graph if it contains any requested instruction."""
    blocks = fn.regions[0]
    pcs = {
        b.name: [
            pc
            for op in b.ops
            for name in op.where.split('"')[1::2]
            if (pc := pc_of(name)) is not None
        ]
        for b in blocks
    }
    if not blocks or (want and not any(want.intersection(at) for at in pcs.values())):
        return
    graph = nx.DiGraph()
    for block in blocks:
        graph.add_node(block.name)
        graph.add_edges_from((block.name, t) for t, _, _ in block.ops[-1].edges())
    pre = dict(zip(nx.dfs_preorder_nodes(graph), range(len(graph))))
    post = dict(zip(nx.dfs_postorder_nodes(graph), range(len(graph))))

    def edge(n, t):
        back = pre[t] <= pre[n] and post[n] <= post[t]
        return f"{'*' if back else ''}{(pcs[t] or [0])[0]:04X}[{t}]"

    print(f"== {fn.prop('sym_name')} entry {(pcs[blocks[0].name] or [0])[0]:04X}")
    for block in blocks:
        n = block.name
        at = pcs[n] or [0]
        print(f"  [{n}] {at[0]:04X}..{at[-1]:04X} ->", *(edge(n, t) for t in graph[n]))
        if verbose:
            print("        " + "; ".join(op.name for op in block.ops))


def main(argv=None):
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("sid")
    ap.add_argument("--pc", action="append", type=lambda s: int(s, 0), default=[])
    ap.add_argument("--ops", action="store_true", help="print each block's operations")
    args = ap.parse_args(argv)
    want, compiler = set(args.pc), emitc.emit

    def hook(text, **kwargs):
        for fn in ir.parse(text).regions[0][0].ops:
            if fn.name == "func.func":
                dump(fn, want, args.ops)
        return compiler(text, **kwargs)

    with patch.object(emitc, "emit", hook):
        code, _, _ = transliterate(Path(args.sid).read_bytes(), "cgengraph.h")
    statements = QueryCursor(CONTROL).captures(PARSER.parse(code.encode()).root_node)
    print("gotos", len(statements.get("goto", ())))
    print("loops", len(statements.get("loop", ())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
