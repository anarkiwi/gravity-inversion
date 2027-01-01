"""Compare value-flow graphs, state machines and PRG sizes of structured and labelled C
(``raw``), or separate translation units and one file (``split``).

Forms that keep behavior keep what derives from what, so the graphs and machines of the two
should match; each difference is an edge one has that the other lacks (docs/flowgraph.md).

    python -m sidlifter.flowcmp OUT TUNE ...  # OUT/TUNE/{raw,reduced}/{*.c,graph.dot,machines.dot}
    python -m sidlifter.flowcmp OUT TUNE --against split  # OUT/TUNE/{split,reduced}/...
    python -m sidlifter.flowcmp OUT TUNE --edges  # every differing edge too
"""

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from unittest.mock import patch
import json
import pathlib
import sys
from collections import Counter

import deity_informant_emitc as emitc
from deity_informant_emitc import function
from tqdm import tqdm

from sidlifter import (
    constructs,
    flowgraph,
    flowsegment,
    transliterate,
)


@contextmanager
def rewrites(on):
    """Isolate scheduling of the same factored blocks with explicit temporaries."""
    emit, schedule = emitc.emit, function.schedule

    def compile_form(*args, options=None, **kwargs):
        selected = replace(options or emitc.Options(), inline=False, outline=False)
        return emit(*args, options=selected, **kwargs)

    def layout(blocks, structured, **kwargs):
        return schedule(blocks, structured and on, **kwargs)

    with (
        patch.object(emitc, "emit", compile_form),
        patch.object(function, "schedule", layout),
    ):
        yield


#: Each form: reduced, as translation units.
FORMS = {"raw": (False, False), "reduced": (True, False), "split": (True, True)}


def edges(g):
    """``{(source, target, kind)}`` of graph ``g``, nodes by name."""
    return {(str(u), str(v), d.get("kind")) for u, v, d in g.edges(data=True)}


def form(psid, mode, d, *, control):
    """``(graph edges, machine edges, PRG bytes)`` of ``psid``'s C in form ``mode`` under
    ``d``."""
    on, split = FORMS[mode]
    with rewrites(on) if control else nullcontext():
        c, h, info = transliterate.transliterate(psid, "gen.h", split=True)
    if not split:
        c = "\n".join(c[name] for name in sorted(c, key=lambda n: n == "gen_host.c"))
    d.mkdir(parents=True, exist_ok=True)
    units = transliterate.write(d, c, h, "gen.h", info=info)
    g, _, q = flowsegment.graphs(units, d / "gen.h")
    (d / "graph.dot").write_text(flowgraph.dot(g), encoding="utf-8")
    (d / "machines.dot").write_text(flowgraph.dot(q), encoding="utf-8")
    prg = transliterate.compile_prg(units)
    return edges(g), edges(q), prg.stat().st_size


def compare(tune, out, every=False, against="raw"):
    """``{part: {against: n, "reduced": n, "lost": {...}, "gained": {...}}, "prg": {form:
    bytes}}`` of ``tune``'s graph and machines in form ``against`` and reduced, ``lost``/``gained``
    counting edges by ``(source, kind)``."""
    psid = (constructs.ROOT / constructs.load(tune)["psid"]).read_bytes()
    got = {
        m: form(psid, m, out / tune / m, control=against == "raw")
        for m in (against, "reduced")
    }
    rows = {}
    for i, part in enumerate(("graph", "machines")):
        a, b = got[against][i], got["reduced"][i]
        rows[part] = {
            against: len(a),
            "reduced": len(b),
            "lost": dict(Counter(f"{u} {k}" for u, _, k in a - b)),
            "gained": dict(Counter(f"{u} {k}" for u, _, k in b - a)),
        }
        if every:
            rows[part]["edges"] = {"lost": sorted(a - b), "gained": sorted(b - a)}
    rows["prg"] = {m: v[2] for m, v in got.items()}
    return rows


def main(argv=None):
    """CLI: compare each tune, print one JSON line per tune; exit 1 when any differs."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", type=pathlib.Path)
    ap.add_argument("tunes", nargs="+")
    ap.add_argument("--edges", action="store_true", help="list every differing edge")
    ap.add_argument(
        "--against", choices=("raw", "split"), default="raw", help="the other form"
    )
    args = ap.parse_args(argv)
    differ = False
    for tune in tqdm(args.tunes, desc="flowcmp", unit="tune"):
        rows = compare(tune, args.out, args.edges, args.against)
        differ |= any(
            rows[p]["lost"] or rows[p]["gained"] for p in ("graph", "machines")
        )
        tqdm.write(json.dumps({tune: rows}))
    return int(differ)


if __name__ == "__main__":
    sys.exit(main())
