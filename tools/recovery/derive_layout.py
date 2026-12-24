"""Infer table columns, cursor recurrence and pointer layout from generated C."""

from collections import defaultdict
from pathlib import Path
import json
import sys
from tqdm import tqdm
from recovery.index_flow import Flow, transient
from recovery.layout_types import infer


def copies(flow):
    """Separate replicated bytes from their backing source and retain all aliases."""
    links = defaultdict(set)
    for key, events in flow.stores.items():
        for _, terms in events:
            links[key].update(o.cell for o in terms if not o.change and o.cell != key)
    links.update(flow.sites.slots)
    return links


def ancestors(links, key):
    """Transitive provenance across direct storage copies."""
    seen = set()
    todo = [key]
    while todo:
        item = todo.pop()
        if item not in seen:
            seen.add(item)
            todo.extend(links.get(item, ()))
    return seen


def selectors(flow, tables):
    """Use minimal reaching index sets so a redirected arm cannot merge columns."""
    uses = defaultdict(set)
    for name, _, origins in flow.sites.reads:
        if name in tables:
            words = frozenset(o.cell for o in origins if o.cell.count("|") == 1)
            raw = frozenset(o.cell for o in origins)
            redirects = {
                o.cell
                for o in origins
                if o.cell in tables
                and not o.change
                and any(
                    flow.types.get(other.cell, {}).get("writable") and not other.change
                    for other in origins
                )
            }
            roots = words or raw - redirects
            if roots:
                uses[name].add(roots)
    return {
        k: frozenset(a for a in values if not any(b < a for b in values))
        for k, values in uses.items()
    }


def split_pairs(flow, links, keys):
    """Trace assembled addresses through snapshots to parallel source columns."""
    addresses = {
        tuple(o.cell.split("|"))
        for _, _, origins in flow.sites.reads
        for o in origins
        if o.cell.count("|") == 1
    }
    pairs = set()
    passive = {
        k: v
        for k, v in links.items()
        if not any(
            o.change and o.cell == k
            for _, terms in flow.stores.get(k, ())
            for o in terms
        )
    }
    for lo, hi in addresses:
        if lo != hi and lo in flow.types and hi in flow.types:
            pairs.add((lo, hi))
        for low in ancestors({**passive, lo: links.get(lo, ())}, lo):
            for high in ancestors({**passive, hi: links.get(hi, ())}, hi):
                if (
                    low != high
                    and low in keys
                    and keys[low].intersection(keys.get(high, ()))
                ):
                    pairs.add((low, high))
    return {
        (a, b)
        for a, b in pairs
        if not any((copy, b) in pairs for copy in links.get(a, ()))
        and not any((a, copy) in pairs for copy in links.get(b, ()))
    }


def groups(flow, pairs, keys, tables, links):
    """Form separate groups for co-indexed columns and split address words."""
    buckets = defaultdict(set)
    for name, indices in keys.items():
        words = {term for index in indices for term in index if term.count("|") == 1}
        if words:
            for term in words:
                low, high = term.split("|")
                for a in ancestors(links, low):
                    for b in ancestors(links, high):
                        buckets["word", a, b].add(name)
        else:
            for index in indices:
                buckets["selector", index].add(name)
    for k, names in flow.sites.outputs.items():
        if all(flow.sites.formal.get(n) and n not in keys for n in names):
            buckets["call", k].update(names & tables)
    for pair in pairs:
        buckets["pair", pair].update(pair)
    for pair in flow.sites.words:
        a, b = pair
        if a in tables and b in tables:
            buckets["value", pair].update(pair)
    candidates = {frozenset(v) for v in buckets.values() if len(v) > 1}
    return sorted(sorted(v) for v in candidates if not any(v < w for w in candidates))


def cursor_roles(flow, links, pairs):
    """A stored recurrence must also contribute to a read address."""
    accesses = defaultdict(set)
    targets = defaultdict(set)
    for name, at, origins in flow.sites.reads:
        for origin in origins:
            for cell in origin.cell.split("|"):
                accesses[cell].add(at)
                if name:
                    targets[cell].add(name)
    result = {}
    for key, events in flow.stores.items():
        steps = [
            at
            for at, terms in events
            if any(
                (o.cell == key and o.change == "step")
                or (
                    o.cell in targets[key]
                    and o.cell != key
                    and not o.change
                    and not flow.types[o.cell]["writable"]
                )
                for o in terms
            )
        ]
        if steps and accesses[key] and not transient(flow, key):
            result[key] = {"role": "position", "updates": steps}
    for lo, hi in sorted(pairs):
        if lo in result and hi in flow.stores:
            result[hi] = {"role": "upper byte", "low": lo}
    for key in list(result):
        for other in sorted(links.get(key, ())):
            if (
                other in flow.stores
                and key in links.get(other, ())
                and other not in result
            ):
                result[other] = {"role": "saved position", "restores": key}
    for key, item in result.items():
        item.update(
            reads=sorted(accesses[key]),
            targets=sorted(targets[key]),
            writes=sorted(flow.writes[key], key=lambda event: event["line"]),
            storage_type=flow.types[key]["type"],
        )
    return result


def join_columns(layouts, keys, pairs, links, cursors):
    """Connect co-indexed address halves with their source columns."""
    sets = []
    for a, b in pairs:
        if a in cursors:
            continue
        for low in links.get(a, ()):
            for high in links.get(b, ()):
                if (low, high) in pairs:
                    sets.append({a, b, low, high})
        for index in keys.get(a, ()):
            if (
                len(index) > 1
                and index <= keys.keys()
                and any(index <= set(group) for group in layouts)
            ):
                sets.append(set(index) | {a, b})
    return sets


def merge(sets):
    """Combine intersecting record fragments."""
    merged = []
    for group in sets:
        keep = []
        for existing in merged:
            if group & existing:
                group.update(existing)
            else:
                keep.append(existing)
        merged = keep + [group]
    return sorted(sorted(x) for x in merged)


def record_links(flow, layouts, keys, pairs, links, *, cursors):
    """Connect parallel arrays to their addressed fields and folded selectors."""
    sets = list(map(set, layouts)) + join_columns(layouts, keys, pairs, links, cursors)
    constants = {k for k, v in flow.types.items() if v["kind"] == "constant"}
    tables = {
        name
        for name, _, _ in flow.sites.reads
        if name and not flow.types[name]["writable"]
    }
    for name, indices in keys.items():
        for index in indices:
            if index & constants and len(index) > 1:
                sets.append(set(index))
            for term in index:
                if term.count("|") != 1:
                    continue
                a, b = term.split("|")
                if (a, b) in pairs and a not in cursors:
                    sets.append({name, a, b})
    for _, _, origins in flow.sites.reads:
        names = {o.cell for o in origins}
        if names & constants and names & tables:
            for name, indices in keys.items():
                if any(
                    index <= names and index.isdisjoint(constants) for index in indices
                ):
                    sets.append({name} | (names & (constants | tables)))
    groups_found = merge(sets)
    included = {field for group in groups_found for field in group}
    return sorted(groups_found + [[name] for name in tables - included])


def lane_groups(flow, layouts):
    """Partition the views of a shared layout by constant pointer slots."""
    result = []
    for layout in layouts:
        lanes = defaultdict(list)
        for field in layout:
            for slot in flow.sites.instances.get(field, ()):
                lanes[slot].append(field)
        result.extend(lanes.values())
    return sorted(result)


def related_stores(flow, cursors):
    """Report peer assignments without claiming a recurrence for inactive fields."""
    readers = defaultdict(set)
    for cell in cursors:
        for write in flow.writes[cell]:
            for src in write["origins"]:
                if src in flow.stores and src not in cursors:
                    readers[write["function"], src].add(cell)
    peers = {}
    for cell, events in flow.writes.items():
        if cell not in cursors:
            for write in events:
                for src in write["origins"]:
                    others = readers.get((write["function"], src))
                    if others:
                        peers[cell] = {
                            "source": src,
                            "siblings": sorted(others),
                            "line": write["line"],
                        }
    return peers


def typed_columns(tables, layouts, pairs, flow, keys):
    """Record field geometry and address expressions independently of names."""
    pointers = {k for pair in pairs for k in pair}
    data = {}
    for name in sorted(tables):
        accesses = flow.sites.field_reads[name]
        selectors_used = sorted(sorted(x) for x in keys.get(name, ()))
        if name in pointers:
            kind = "address byte"
        elif any("|" in x for selector in selectors_used for x in selector):
            kind = "indirect"
        elif any(name in group for group in layouts):
            kind = "parallel"
        else:
            kind = "indexed"
        data[name] = {
            "accesses": accesses,
            "selectors": selectors_used,
            "reads": [site["line"] for site in accesses],
            "kind": kind,
        }
    return data


def derive(source, header):
    """Analyze one translation unit without external metadata."""
    types = infer(source, header)
    return summarize(Flow(source, types, header).collect())


def summarize(flow):
    """Build a layout from the same data flow used by C emission."""
    types = flow.types
    tables = {
        name for name, _, _ in flow.sites.reads if name and not types[name]["writable"]
    }
    links = copies(flow)
    keys = selectors(flow, tables)
    pairs = split_pairs(flow, links, keys)
    layouts = groups(flow, pairs, keys, tables, links)
    cursors = cursor_roles(flow, links, pairs)
    return {
        "records": record_links(flow, layouts, keys, pairs, links, cursors=cursors),
        "lanes": lane_groups(flow, layouts),
        "tables": typed_columns(tables, layouts, pairs, flow, keys),
        "address_types": [
            {"low": a, "high": b, "type": "uint16_t"} for a, b in sorted(pairs)
        ],
        "related_stores": related_stores(flow, cursors),
        "types": types,
        "groups": layouts,
        "pairs": sorted(pairs),
        "cursors": cursors,
    }


def run(root, dest):
    """Keep a per-input report even when no positions are found."""
    dest.mkdir(exist_ok=True, parents=True)
    for path in tqdm(sorted(root.glob("*/lift.c")), unit="lift"):
        data = derive(
            path.read_text(encoding="ascii"),
            path.with_suffix(".h").read_text(encoding="ascii"),
        )
        (dest / (path.parent.name + ".json")).write_text(
            json.dumps(data, sort_keys=True, indent=2), encoding="ascii"
        )


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
