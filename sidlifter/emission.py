"""Residue tied to cgen emission and individual instruction sites."""

from bisect import bisect_right
from collections import defaultdict

import numpy as np
from deity_informant_analysis.masks import runs
from deity_informant.cgen import cost
from jennings_handler import voices

from sidlifter import (
    cflow,
    csyntax,
    costs,
    emitmetrics,
)

#: The child holding a statement's condition, by statement kind.
CONDITION = dict.fromkeys(("IfStmt", "WhileStmt", "ConditionalOperator"), 0)
CONDITION.update(DoStmt=1, ForStmt=2)

#: The residue kind of each of deity-informant's cost site kinds.
KIND = {"E1": "duplicate-code", "E2": "duplicate-check"}


INIT_TABLES = {
    "CGEN_IO_N": "I/O writes",
    "CGEN_LIT_N": "literal bytes",
    "CGEN_CP_N": "block copies",
}


def bounds(info):
    """Named allocation bounds in the census's region format."""
    out = {}
    for name, (lo, hi) in info.get("memory", {}).items():
        out[f"{name}_ORG"] = lo
        out[f"{name}_LEN"] = hi - lo + 1
    for name, base in info.get("layout", {}).get("views", {}).items():
        ends = [
            hi
            for key, (_, hi) in info["memory"].items()
            if emitmetrics.contains(info, key, base)
        ]
        if len(ends) == 1:
            out[f"{name}_ORG"] = base
            out[f"{name}_LEN"] = ends[0] - base + 1
    for name, (array, offset) in info.get("field_aliases", {}).items():
        out[f"{name}_ORG"] = out[f"{array}_ORG"] + offset
        out[f"{name}_LEN"] = out[f"{array}_LEN"] - offset
    return out


def indexed(name, args, info):
    """Range a portable helper can access after wrapping the sum to 16 bits."""
    op, _, suffix = (name or "").partition("_")
    suffix = suffix.rstrip("_")
    region = suffix.removesuffix("_at")
    store = op == "store"
    span = info.get("memory", {}).get(region)
    if (
        not span
        or op not in ("read", "store")
        or suffix == region
        or len(args) != 2 + store
    ):
        return None
    lo, hi = span
    left, right = map(cflow.interval, args[:2])
    start, end = left[0] + right[0], left[1] + right[1]
    if start // 65536 == end // 65536:
        lo = max(lo, start % 65536)
        hi = min(hi, end % 65536)
    return (lo, hi, store) if lo <= hi else None


def io_writes(keep, info):
    """Count writes in the selected state when its prologue replays init."""
    if info.get("prologue") != "replayed":
        return 0
    return sum(int(write) for _, _, write in keep["states"][0].io)


def replayed_init(lift, pc, site):
    """Count replayed writes and archived init table lengths."""
    counts = {"CGEN_IO_N": lift.init_writes, **lift.defs}
    return [
        site("replayed-init", pc, f"{counts[k]} {what}")
        for k, what in INIT_TABLES.items()
        if counts.get(k)
    ]


def _uses(info):
    """Attribute every table use, including copied or fused instruction origins."""
    uses = defaultdict(list)
    for lines in info["source_maps"].values():
        for origins in lines.values():
            for loc in origins:
                table = loc.partition('"tables:')[2].partition('"')[0]
                if loc.startswith('"tables:') and (
                    site := info["table_accesses"].get(int(table))
                ):
                    store, pcs = site
                    owners = set(pcs).union(emitmetrics.origins({0: [loc]})[0])
                    for pc in owners:
                        uses[pc, store].append(owners)
    return uses


def _certified(facts, info):
    """One printed access at one PC accounted for by a single certified slot."""
    if (
        not facts.certificates
        or not facts.slots
        or not all(
            (c.get("exact") or {}).get("claim") == "exact" for c in facts.certificates
        )
    ):
        return
    uses = _uses(info)
    for (pc, store), addresses in facts.accesses.items():
        if (
            uses[pc, store] == [{pc}]
            and len((facts.banks or {}).get(pc, ())) <= 1
            and (pc, store, 1) not in facts.slots
            and len(addresses) > 1
            and facts.slots.get((pc, store, 0)) == addresses
        ):
            yield pc, store, addresses


def held_sites(facts, info):
    """Disjoint exact accesses at emitted PCs contained in a single allocation."""
    for pc, store, addresses in _certified(facts, info):
        first, last = min(addresses), max(addresses)
        if len(addresses) == last - first + 1:
            continue
        matches = [
            name
            for name, (lo, hi) in info["memory"].items()
            if lo <= first
            and last <= hi
            and all(
                (a - lo) % info.get("strides", {}).get(name, 1) == 0 for a in addresses
            )
            and (
                name not in info.get("indices", {})
                or set(addresses).issubset(info["indices"][name])
            )
        ]
        packed = [
            name
            for name in matches
            if name in info.get("indices", {}) or name in info.get("strides", {})
        ]
        if packed:
            matches = packed
        if len(matches) != 1:
            continue
        at = np.array(sorted(addresses), dtype=np.intp)
        ends = np.flatnonzero(np.diff(at) > 1)
        yield {
            "construct": "table-write" if store else "table-read",
            "pcs": [pc],
            "c": matches[0],
            **({"packed": True} if packed else {}),
            "exact_runs": list(
                zip(at[np.r_[0, ends + 1]].tolist(), at[np.r_[ends, -1]].tolist())
            ),
        }


def sites(info, site):
    """The duplicate-code and duplicate-check sites of a lift's `info`, each made by
    `site(kind, pc, detail)`."""
    return [site(KIND[k], pc, d) for k, pc, d in cost.sites(info["emission"])]


def voice_stores(keep):
    """Certified PC and register pairs for the play states used by cgen."""
    families = []
    if "facts" in keep:
        families = voices.evidence(
            keep["facts"],
            bytes(keep["states"][0].memory),
            layout=keep.get("layout"),
        )["families"]
    return frozenset(
        (store["pc"], store["address"])
        for family in families
        for store in family["stores"]
        if "bank" not in store
    )


def hull_gaps(records, regions, masks, site, *, logical=False):
    """Held bytes skipped by a single certified table access, per original PC; ``regions`` is
    the ``(origin, length)`` of each array and row accessor."""
    held = np.zeros(0x10000, bool)
    for mask in masks.values():
        held |= mask
    found = set()
    for record in records:
        kind = record["construct"]
        exact = record.get("exact_runs", ())
        if kind not in ("table-read", "table-write") or len(exact) < 2:
            continue
        name = record["c"]
        if len(record["pcs"]) != 1 or name not in regions:
            continue
        covered = masks[name] if not logical and record.get("packed") else held
        lo, gaps = _skipped(regions[name], exact, None if logical else covered)
        if gaps.any():
            spans = ", ".join(
                f"${lo+a:04X}" if n == 1 else f"${lo+a:04X}-${lo+a+n-1:04X}"
                for a, n in runs(gaps)
            )
            detail = f"{kind} {name} {spans} ({gaps.sum()} B)"
            found.add(site("hull-gap", record["pcs"][0], detail))
    return sorted(found)


def constant_voices(lift, records, functions, site):
    """C constant stores from a proven SID voice family at the attributed PC."""
    if not lift.voice_stores:
        return []
    starts = csyntax.line_starts(lift.unit.text)
    lines = emitmetrics.origins(lift.info.get("source_maps", {}).get(None, {}))
    writers = {
        starts[r["lines"][0] - 1] + r["column"] - 1: r["pcs"][0]
        for r in records
        if r["construct"] == "io-write"
        and len(r["pcs"]) == 1
        and r["function"] != "cgen_init"
    }
    out = []
    for nodes in functions:
        for node, _ in nodes:
            if node.get("kind") != "CallExpr" or costs.callee(node) != "io_write":
                continue
            offset = lift.unit.span(node)[0]
            pc = writers.get(offset)
            if pc is None:
                candidates = lines.get(bisect_right(starts, offset), ())
                if len(candidates) == 1:
                    pc = next(iter(candidates))
            a = cflow.constant(node["inner"][1])
            if (pc, a) in lift.voice_stores:
                out.append(
                    site("constant-voice", pc, f"voice register ${a:04X} constant")
                )
    return out


def gotos(provenance, mapped, site):
    """Count a known edge once, retaining transfers without a unique target by location."""
    edges = {tuple(e) for e in provenance.get("gotos", ()) if e[1] is not None}
    result = []
    for name, fn in provenance["functions"].items():
        for line, label, source, target in fn.get("transfers", ()):
            if target is None:
                at = fn["entry"] if source is None else source
                result.append(site("goto", at, f"{name}:{line} goto {label}"))
            else:
                edges.add((source, target))
    for a, b in edges - mapped:
        if a is None:
            result.append(site("goto", b, f"goto ${b:04X} from no instruction"))
        else:
            result.append(site("goto", a, f"goto ${b:04X}"))
    return sorted(result)


def held_masks(info, held, blocks, include_objects):
    """Mask each allocation at its original addresses, leaving zero padding out."""
    out = {}
    fields = info.get("state", {}).get("fields", {})
    arrays = list(held)
    if include_objects:
        arrays += [(name, pts[0], pts[-1] - pts[0] + 1) for name, pts in fields.items()]
    for name, org, n in arrays:
        if not include_objects and name in info.get("windows", {}):
            continue
        m = np.zeros(0x10000, bool)
        step = info.get("strides", {}).get(name, 1)
        windows = info.get("windows", {}).get(name, {})
        for start, last in windows.values() or [(org, org + n - 1)]:
            m[start : last + 1 : step] = True
        if points := fields.get(name) or info.get("indices", {}).get(name):
            m.fill(False)
            m[list(points)] = True
        for lo, hi in info.get("padding", {}).get(name, ()):
            m[lo : hi + 1] = False
        for _, _, padding in blocks.values():
            for lo, hi in padding:
                m[lo : hi + 1] = False
        out[name] = m
    return out


def table_regions(info, held, regs):
    """Array bounds including aliases and row views."""
    out = regs.copy()
    out.update((name, (org, n)) for name, org, n in held)
    for name, points in info.get("state", {}).get("fields", {}).items():
        out[name] = (points[0], points[-1] - points[0] + 1)
    for name, view in info.get("access_aliases", {}).items():
        if view["indexed"] and view["region"] in regs:
            out[name] = regs[view["region"]]
    for name, row in info.get("rows", {}).items():
        org = regs[row["array"]][0] + row["offset"]
        out[name] = org, 0x10000 - org
    return out


def overlaps(masks, code, unwritten, readers, site):
    """Group allocation overlaps by the accesses reaching them."""
    out = []
    for name, m in masks.items():
        for kind, mask in (
            ("code-as-data", m & code),
            ("unwritten-held", m & unwritten),
        ):
            cause = {}
            for lo, n in runs(mask):
                hi = lo + n - 1
                cause.setdefault(readers(lo, hi), []).append((lo, hi))
            for who, rs in cause.items():
                n = sum(hi - lo + 1 for lo, hi in rs)
                spans = ", ".join(
                    f"${lo:04X}" if lo == hi else f"${lo:04X}-${hi:04X}"
                    for lo, hi in rs
                )
                out.append(site(kind, rs[0][0], f"{name} {spans} ({n} B): {who}"))
    return out


def _skipped(span, exact, held):
    base, size = span
    lo, end = max(base, exact[0][0]), min(base + size, exact[-1][1] + 1)
    gaps = np.ones(max(0, end - lo), bool) if held is None else held[lo:end].copy()
    for first, last in exact:
        if first < end and last >= lo:
            gaps[max(0, first - lo) : last + 1 - lo] = False
    return lo, gaps


def held_arrays(info, header, defs):
    """Header spans and ordinary non-scalar backing arrays."""
    held = [
        (a, defs[f"{a}_ORG"], defs[f"{a}_LEN"])
        for a in cflow.header_list(header, "CGEN_ARRAYS")
    ]
    held += [
        (name, lo, hi - lo + 1)
        for name, (lo, hi) in info.get("memory", {}).items()
        if name not in info.get("state", {}).get("vars", {})
        and name not in info.get("state", {}).get("fields", {})
    ]
    return held


def decisions(n, up):
    """The atoms of the condition a statement or expression decides; none for a test
    with an arm that traps, the statement after an `if` whose arm leaves its arm too.
    """
    kind, inner = n.get("kind"), n.get("inner", ())
    if kind == "SwitchStmt":
        return [inner[0]]
    if kind == "IfStmt" and any(
        cflow.calls(s, ("trap",)) for s in inner[1:] + cflow.after_if(n, up)
    ):
        return []
    at = CONDITION.get(kind)
    if at is None or at >= len(inner) or not inner[at]:
        return []
    return [a for a in cflow.atoms(inner[at]) if cflow.constant(a) is None]


def constant_select(n):
    """Whether a ternary expression chooses between two constant integer values."""
    return n.get("kind") == "ConditionalOperator" and all(
        cflow.constant(arm) is not None for arm in n["inner"][1:]
    )
