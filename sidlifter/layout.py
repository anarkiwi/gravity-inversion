"""The memory layout of a PSID tune's play routine, from deity-informant-memory (see
``docs/layout.md``).

``python -m sidlifter.layout SIDFILE [--song N] [--max-cycles C] [--json OUT]``: init on the
reference, play's run facts certified from the state it leaves (deity_informant_evidence),
deity-informant-memory's
layout of them, and the map of its regions.
"""

import os

for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "2")

# pylint: disable=wrong-import-position
import argparse  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
from collections import Counter  # noqa: E402
from pathlib import Path  # noqa: E402

from deity_informant_analysis.masks import mask, runs, within  # noqa: E402
from deity_informant.memory_adapter import extents  # noqa: E402

from sidlifter import runscope  # noqa: E402
from sidlifter.smclabel import sidfile  # noqa: E402
from sidlifter.wpcorpus import flat_init, header, volatile_of  # noqa: E402


def _site_pc(label):
    """The instruction address of a deity-informant-memory site label (``R$100C``, ``W$101A``)."""
    return int(label.split("$")[1], 16)


def _evidence(pcs, kind="ea"):
    return sorted({f"{kind}@{pc:04X}" for pc in pcs})


def _sites(dc):
    """``{base: {pc}}``: the instructions of the sites of deity-informant-memory's tables, by
    base."""
    out = {}
    for o in dc["objects"]:
        for t in o["tables"]:
            out.setdefault(t["base"], set()).update(map(_site_pc, t["sites"]))
    return out


def pointers(dc):
    """``pointer`` regions of deity-informant-memory's ``pointers``: one per pointer pair, the
    targets its
    certified runs take over every access through it and the index range they add."""
    by = {}
    for p in dc["pointers"]:
        if len(p["pointer"]) != 2:
            continue
        r = by.setdefault(
            p["pointer"][0],
            {"targets": set(), "index": list(p["index"]), "pcs": set()},
        )
        r["targets"].update(p["targets"])
        r["index"] = [
            min(r["index"][0], p["index"][0]),
            max(r["index"][1], p["index"][1]),
        ]
        r["pcs"].add(p["pc"])
    return [
        {
            "kind": "pointer",
            "base": b,
            "size": 2,
            "fields": [{"offset": 0, "width": 2}],
            "evidence": _evidence(r["pcs"], "ops"),
            "targets": sorted(r["targets"]),
            "index": r["index"],
        }
        for b, r in sorted(by.items())
    ]


def address_tables(dc, image, stored):
    """``address_table`` regions of deity-informant-memory's ``address_tables``: the entries at
    the index
    values the certified runs take at the low half, the image's ``targets`` where play stores
    no entry byte."""
    out, sites = [], _sites(dc)
    for t in dc["address_tables"]:
        lo, hi, ix = t["lo"], t["hi"], t["entries"]
        b, d = min(lo, hi), abs(hi - lo)
        r = {
            "kind": "address_table",
            "base": b,
            "fields": [{"offset": 0, "width": 1}, {"offset": d, "width": 1}],
            "words": [[lo - b, hi - b]],
            "pointers": [t["pointer"]],
            "evidence": _evidence(sites.get(lo, set()) | sites.get(hi, set())),
        }
        if ix:
            r |= {"stride": 1, "count": ix[-1] - ix[0] + 1}
            r["extent"] = [b + ix[0], b + d + ix[-1]]
            ent = table_entries(r)
            if not any(stored[a] for e in ent for a in e):
                r["targets"] = [image[a] | image[c] << 8 for a, c in ent]
            else:
                r["written"] = True
        out.append(r)
    return out


def tables(dc):
    """``record`` (several fields) or ``array`` regions of deity-informant-memory's tables."""
    out = []
    for o in dc["objects"]:
        for t in o["tables"]:
            fields = [{"offset": f, "width": 1} for f in t["fields"]]
            out.append(
                {
                    "kind": "record" if len(fields) > 1 else "array",
                    "base": t["base"],
                    "stride": t["stride"],
                    "count": (t["end"] - t["start"]) // t["stride"],
                    "extent": [t["start"], t["end"] - 1],
                    "size": t["end"] - t["start"],
                    "fields": fields,
                    "index": "",
                    "evidence": _evidence(map(_site_pc, t["sites"])),
                }
            )
    return out


def parallel(dc):
    """``parallel_array`` regions of deity-informant-memory's ``types`` of several fields: arrays
    one index
    reaches together (a struct of arrays), with the word pairs among them."""
    out, sites = [], _sites(dc)
    for t in dc["types"]:
        if len(t["fields"]) < 2:
            continue
        m = t["fields"][0][0]
        pcs = set().union(*(sites.get(f[0], set()) for f in t["fields"]))
        out.append(
            {
                "kind": "parallel_array",
                "base": m,
                "stride": 1,
                "count": t["records"],
                "extent": [m, max(f[1] for f in t["fields"])],
                "fields": [{"offset": f[0] - m, "width": 1} for f in t["fields"]],
                "words": [[a - m, b - m] for a, b in t["words"]] or None,
                "index": "",
                "evidence": _evidence(pcs),
            }
        )
    return [{k: v for k, v in r.items() if v is not None} for r in out]


def regions(dc, image, stored, volatile):
    """The map's regions of deity-informant-memory layout JSON ``dc``, those in a ``volatile`` range
    marked ``io``."""
    out = address_tables(dc, image, stored) + pointers(dc) + parallel(dc) + tables(dc)
    for r in out:
        if within(r.get("extent", [r["base"]])[0], volatile):
            r["io"] = True
    return out


def song_layout(data, song=1, max_cycles=2_000_000, scope=None):
    """The layout map of a PSID file's play routine for ``song``: deity-informant-memory's layout
    of play's
    certified run facts from the state init leaves over ``scope`` (a
    :class:`runscope.Asked`), as ``regions``, with the ``tune`` header fields, the ``scope``
    held, the init's ``init_halt``, and play's executed ``starts`` and ``accessed`` addresses.
    """
    hdr, tune = header(data), sidfile(data)
    if hdr is None or tune is None or hdr["kind"] != "PSID" or not hdr["play"]:
        raise ValueError("not a PSID tune with a play routine")
    row = hdr | {"song": song, "init": tune[2]}
    state, r = flat_init(tune[1], row, max_cycles)
    vol, play, mem = volatile_of(row), hdr["play"], bytes(state)
    held = runscope.held(scope, [(data, song - 1)])
    facts = runscope.certify([mem], play, vol, held)
    dc = extents.layout(facts, [mem], [play], vol, None, {}).json()
    stored = mask(
        at=[a for (_, st), at in facts.accesses.items() if st for a in at], size=65536
    )
    tune = {k: hdr[k] for k in ("init", "play", "songs")} | {"song": song}
    return {
        "regions": regions(dc, mem, stored, vol),
        "conflicts": [],
        "tune": tune,
        "scope": held.json(),
        "init_halt": r["halt"],
        "starts": sorted(facts.executed),
        "accessed": accessed(facts),
    }


def accessed(facts):
    """Maximal ``[lo, hi]`` runs of the addresses play's certified accesses reach."""
    at = mask(at=[a for at in facts.accesses.values() for a in at], size=65536)
    return [[lo, lo + n - 1] for lo, n in runs(at)]


def table_entries(r):
    """``[(lo, hi)]`` byte addresses of an address table's entries at the index values its
    extent spans; empty without index evidence."""
    if "extent" not in r:
        return []
    (lo, hi), a, s = r["words"][0], r["extent"][0], r["stride"]
    return [(a + lo + k * s, a + hi + k * s) for k in range(r["count"])]


def elements(r):
    """Start addresses of a record's or array's elements (``count`` of them, ``stride`` apart,
    aligned to ``base``)."""
    b, s = r["base"], r["stride"]
    a = b + (r["extent"][0] - b) // s * s
    return [a + k * s for k in range(r["count"])]


def address_bytes(regs):
    """``{address: "lo"|"hi"}`` of the address bytes a map implies: table entries and the
    bytes of pointers."""
    out = {}
    for r in regs:
        pairs = table_entries(r) if r["kind"] == "address_table" else []
        pairs += [(r["base"], r["base"] + 1)] if r["kind"] == "pointer" else []
        for lo, hi in pairs:
            out[lo], out[hi] = "lo", "hi"
    return out


def summary(m):
    """Region counts by kind (devices apart) and the conflict count."""
    kinds = Counter(r["kind"] + (" (io)" if r.get("io") else "") for r in m["regions"])
    return dict(sorted(kinds.items())) | {"conflicts": len(m["conflicts"])}


def describe(r):
    """One line for a region."""
    kind = r["kind"] + ("*" if r.get("io") else "")
    out = f"{kind:<14} ${r['base']:04X}"
    if "extent" in r:
        out += f"-${r['extent'][1]:04X}"
    for k in ("stride", "count", "index"):
        if k in r:
            out += f" {k}={r[k]}"
    out += " fields=" + ",".join(f"{f['offset']}:{f['width']}" for f in r["fields"])
    if "words" in r:
        out += f" words={r['words']}"
    if r.get("targets"):
        t = r["targets"]
        more = "..." if len(t) > 4 else ""
        out += " targets=" + ",".join(f"${v:04X}" for v in t[:4]) + more
    return out


def main(argv=None):
    """Print the layout map of a PSID's play routine."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sidfile")
    ap.add_argument("--song", type=int, default=1)
    ap.add_argument("--max-cycles", type=int, default=2_000_000)
    ap.add_argument("--json", help="write the layout map here")
    runscope.arguments(ap)
    args = ap.parse_args(argv)
    m = song_layout(
        Path(args.sidfile).read_bytes(),
        args.song,
        args.max_cycles,
        runscope.asked(args),
    )
    for r in m["regions"]:
        print(describe(r))
    for c in m["conflicts"]:
        print("conflict", json.dumps(c))
    print(json.dumps(summary(m) | {"scope": runscope.spell(m["scope"])}))
    if args.json:
        Path(args.json).write_text(json.dumps(m), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
