"""Write guarded player transitions as JSON and Graphviz DOT."""

import argparse
import json
from pathlib import Path

from tqdm import tqdm
from wayward_eagle.census import Unit

from recovery.objects import C64
from recovery.stateflow import recover


def _graph(group, j, graph):
    prefix = f"g{group}_{j}_"
    yield f'{prefix}start [shape=oval,label={json.dumps(graph["function"])}];'
    for i in graph["start"]:
        yield f"{prefix}start -> {prefix}{i};"
    for i, node in graph["nodes"].items():
        kind = node["kind"]
        label = kind
        if "source" in node:
            label += f' L{node["line"]}\n{node["source"]}'
        shape = "diamond" if kind == "guard" else "box"
        yield f"{prefix}{i} [shape={shape},label={json.dumps(label)}];"
        if "callee" in node:
            yield f'{prefix}{i} -> g{group}_{node["callee"]}_start [style=dashed];'
        for arm in node.get("arms", ()):
            for dest in arm["targets"]:
                yield f'{prefix}{i} -> {prefix}{dest} [label={json.dumps(arm["label"])}];'


def diagram(groups):
    """Render first writes and exits for each declaration and bound lane."""
    yield "digraph updates {"
    for i, group in enumerate(groups):
        title = group["cell"]
        if group["lane"] is not None:
            title += f' (lane {group["lane"]})'
        yield f"subgraph cluster_{i} {{"
        yield f"label={json.dumps(title)};"
        for j, graph in enumerate(group["graphs"]):
            yield from _graph(i, j, graph)
        yield "}"
    yield "}"


def main(argv=None):
    """Read one generated translation unit with its private header."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--entry", default="cgen_play")
    args = parser.parse_args(argv)
    with tqdm(total=3, unit="stage") as progress:
        unit = Unit(args.source, args=[f"-I{C64}", f"-I{C64.parent}"])
        progress.update()
        report = recover(unit, args.entry)
        progress.update()
        args.out.mkdir(exist_ok=True, parents=True)
        (args.out / "state.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf8"
        )
        (args.out / "state.dot").write_text(
            "\n".join(diagram(report["state"])) + "\n", encoding="utf8"
        )
        progress.update()


if __name__ == "__main__":
    main()
