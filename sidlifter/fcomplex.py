"""Cognitive complexity of generated C (docs/fcomplex.md): clang-tidy's per-function score,
each increment with its construct and nesting penalty.
"""

import argparse
import json
import pathlib
import subprocess
import sys
from collections import Counter, defaultdict

from tqdm import tqdm

from sidlifter import accessors
from sidlifter.constructs import ROOT

CHECK = "readability-function-cognitive-complexity"
CONFIG = (
    f"{{CheckOptions: {{{CHECK}.Threshold: 0, {CHECK}.DescribeBasicIncrements: true}}}}"
)
WARN = (": warning: function '", "' has cognitive complexity of ")
NOTE = (": note: +", ", including nesting penalty of ")
KINDS = ("if", "else", "for", "while", "do", "switch", "goto", "&&", "||", "?", "catch")

#: The llvm-mos SDK's C64 headers, copied out of its image (docs/fcomplex.md).
SDK = ROOT / "out" / "mos-sdk"


def flags(includes):
    """The clang flags parsing a tune's C for the C64 with `includes`."""
    dirs = [*includes, SDK / "c64", SDK / "commodore", SDK / "common"]
    return ["-D__C64__", "-w", *(f"-I{d}" for d in dirs)]


def kind(lines, n, col):
    """The construct an increment at line `n`, column `col` counts."""
    text = lines[n - 1][col - 1 :]
    return next(
        (k for k in KINDS if text.startswith(k)),
        text.split()[0] if text.split() else "?",
    )


def _leading(text):
    """The number ``text`` begins with, 0 when there is none."""
    return int(text[: len(text) - len(text.lstrip("0123456789"))] or 0)


def increments(path, includes):
    """{function: [(line, kind, points, nesting penalty)]} by clang-tidy's cognitive complexity
    of `path`, each function with any increment."""
    path = pathlib.Path(path)
    args = ["clang-tidy", str(path), f"--checks=-*,{CHECK}", f"--config={CONFIG}", "--"]
    args += flags(includes)
    out = subprocess.run(args, capture_output=True, text=True, check=False).stdout
    lines, got, fn = (
        path.read_text(encoding="utf-8").splitlines(),
        defaultdict(list),
        None,
    )
    for row in out.splitlines():
        place, warned, rest = row.partition(WARN[0])
        if warned and WARN[1] in rest:
            here = pathlib.Path(place.rsplit(":", 2)[0]) == path.resolve()
            fn = rest.partition(WARN[1])[0] if here else None
            continue
        place, noted, rest = row.partition(NOTE[0])
        source, *at = place.rsplit(":", 2)
        if noted and fn and pathlib.Path(source) == path.resolve():
            n, col = map(int, at)
            points, _, penalty = rest.partition(NOTE[1])
            got[fn].append(
                (n, kind(lines, n, col), _leading(points), _leading(penalty))
            )
    return got


def summarize(incs):
    """{measure: value} of increments `incs`."""
    by = Counter()
    for _, k, pts, _ in incs:
        by[k] += pts
    return {
        "cognitive": sum(p for _, _, p, _ in incs),
        "nesting": sum(n for *_, n in incs),
        "gotos": sum(1 for _, k, _, _ in incs if k == "goto"),
        "by construct": dict(by.most_common()),
    }


def score(paths, includes=()):
    """{"total": summary, "functions": {function: summary}} of the C at `paths` (a file or a
    translation's units), each file's own directory and the driver's on the include path.
    """
    paths = [paths] if isinstance(paths, (str, pathlib.PurePath)) else paths
    inc = {}
    with accessors.counted(paths) as copies:
        for path, copy in zip(map(pathlib.Path, paths), copies):
            inc.update(
                increments(copy, [path.parent, ROOT / "sidlifter" / "c64", *includes])
            )
    fns = {f: summarize(v) for f, v in inc.items()}
    total = summarize([i for v in inc.values() for i in v])
    return {"total": {**total, "scored functions": len(fns)}, "functions": fns}


def main(argv=None):
    """CLI: one JSON line per C file, its total and its `--top` most complex functions; with
    `--units`, one line of all the files as one translation's units."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("c", nargs="+", type=pathlib.Path)
    ap.add_argument("--top", type=int, default=5, help="functions listed per file")
    ap.add_argument("--units", action="store_true", help="score the files as one")
    args = ap.parse_args(argv)
    for c in tqdm([args.c] if args.units else args.c, desc="fcomplex", unit="file"):
        got = score(c)
        top = sorted(got["functions"].items(), key=lambda x: -x[1]["cognitive"])[
            : args.top
        ]
        tqdm.write(
            json.dumps(
                {
                    " ".join(map(str, c)) if args.units else str(c): got["total"],
                    "top": {f: s["cognitive"] for f, s in top},
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
