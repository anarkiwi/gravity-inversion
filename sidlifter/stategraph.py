"""Write guarded player transitions as JSON and Graphviz DOT."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from tqdm import tqdm
from c_clearly.census import Unit

from sidlifter import csyntax
from sidlifter.recovery.cells import machines
from sidlifter.recovery.objects import C64
from sidlifter.recovery.stateflow import recover


def _graph(group, j, graph):
    prefix = f"g{group}_{j}_"
    yield f'{prefix}start [shape=oval,label={json.dumps(graph["function"])}];'
    for i in graph["start"]:
        yield f"{prefix}start -> {prefix}{i};"
    for i, node in graph["nodes"].items():
        kind = node["kind"]
        label = "restart and retry" if node.get("retry") else kind
        if "source" in node:
            label += f' L{node["line"]}\n{node["source"]}'
        shape = {
            "guard": "diamond",
            "return": "oval",
            "hold": "oval",
            "call": "component",
        }.get(kind, "box")
        fill = {
            "guard": "#fff3cf",
            "other write": "#ffdfdf",
            "call": "#e8f0fa",
            "return": "#f4f5f7",
            "hold": "#f4f5f7",
        }.get(kind, "#def4e9")
        yield (
            f"{prefix}{i} [shape={shape},label={json.dumps(label)},"
            f'style=filled,fillcolor="{fill}"];'
        )
        if j == 0 and kind in ("return", "hold"):
            yield f'{prefix}{i} -> {prefix}start [label="next tick",constraint=false];'
        if "callee" in node:
            yield f'{prefix}{i} -> g{group}_{node["callee"]}_start [style=dashed];'
        for dest in node.get("next", ()):
            style = ' [label="after return",style=dotted]' if "callee" in node else ""
            yield f"{prefix}{i} -> {prefix}{dest}{style};"
        for arm in node.get("arms", ()):
            for dest in arm["targets"]:
                yield f'{prefix}{i} -> {prefix}{dest} [label={json.dumps(arm["label"])}];'


def _clusters(groups, roles):
    """Combine lanes only when vertices, predicates and call targets agree."""
    clusters = defaultdict(list)
    for group in groups:
        key = group["cell"], json.dumps(group["graphs"], sort_keys=True)
        clusters[key].append(group)
    for peers in clusters.values():
        group = peers[0]
        lanes = sorted({p["lane"] for p in peers if p["lane"] is not None})
        title = group["cell"]
        if role := roles.get(title.partition("[")[0], {}).get("role"):
            title += f" [{role}]"
        if lanes:
            label = "lane" if len(lanes) == 1 else "lanes"
            title += f' ({label} {", ".join(map(str, lanes))})'
        yield title, group["graphs"]


def diagram(groups, roles=None):
    """Render the guarded sequence of writes with call-site continuations."""
    yield "digraph updates {"
    yield 'graph [rankdir=TB, bgcolor="white", fontname="Helvetica", pack=true];'
    yield 'node [fontname="Helvetica", fontsize=10, color="#254768"];'
    yield 'edge [fontname="Helvetica", fontsize=9, color="#406381"];'
    for i, (title, graphs) in enumerate(_clusters(groups, roles or {})):
        yield f"subgraph cluster_{i} {{"
        yield f"label={json.dumps(title)};"
        for j, graph in enumerate(graphs):
            yield from _graph(i, j, graph)
        yield "}"
    yield "}"


def main(argv=None):
    """Read one generated translation unit with its private header."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--entry", default="cgen_play")
    parser.add_argument(
        "--cell", help="only diagram this spelling, including its subscript"
    )
    parser.add_argument("--lane", type=int, help="only diagram this bound lane")
    args = parser.parse_args(argv)
    with tqdm(total=3, unit="stage") as progress:
        unit = Unit(args.source, args=[f"-I{C64}", f"-I{C64.parent}"])
        progress.update()
        report = recover(unit, args.entry)
        code = args.source.read_text(encoding="utf8")
        headers = [
            (args.source.parent / name).read_text(encoding="utf8")
            for name in csyntax.includes(code)
            if (args.source.parent / name).exists()
        ]
        report["machines"] = machines(code, "\n".join(headers), args.entry)
        progress.update()
        selected = [
            group
            for group in report["state"]
            if (args.cell is None or group["cell"] == args.cell)
            and (args.lane is None or group["lane"] == args.lane)
        ]
        if not selected and (args.cell is not None or args.lane is not None):
            parser.error("no matching state")
        args.out.mkdir(exist_ok=True, parents=True)
        (args.out / "state.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf8"
        )
        (args.out / "state.dot").write_text(
            "\n".join(diagram(selected, report["machines"])) + "\n", encoding="utf8"
        )
        progress.update()


if __name__ == "__main__":
    main()
