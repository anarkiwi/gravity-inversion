"""Give generated C temporaries names supported by inferred storage roles."""

from collections import Counter, defaultdict
import re
from recovery.index_flow import strip, storage
from recovery.traversal import field, text


def _origins(flow, fn, key):
    """Require every reaching definition and actual to resolve."""
    assignments = [flow.assigned(fn, n) for _, _, n in flow.defs[fn.name].get(key, ())]
    if key in fn.params:
        actuals = flow.actual.get((fn.name, key), ())
        if not actuals:
            return set()
        assignments.extend(flow.resolve(caller, arg) for caller, arg in actuals)
    if not all(assignments):
        return set()
    return set().union(*assignments)


def _loaded(origins, names):
    """Distinguish an assembled word from a byte, index or increment."""
    cells = {o.cell for o in origins}
    if len(cells) != 1:
        return None
    key = cells.pop()
    changes = {o.change for o in origins}
    if key.count("|") == 1 and changes == {""}:
        lo, hi = [names.get(k, "") for k in key.split("|")]
        return lo[:-3] if lo.endswith("_lo") and hi == lo[:-3] + "_hi" else None
    name = names.get(key)
    if not name or "projection" in changes:
        return None
    if name.endswith("_pos"):
        return "next_" + name if changes == {"step"} else name[:-4] + "_offset"
    if changes != {""}:
        return None
    match = re.fullmatch(r"(\w+)_(?:field|col)(\d+)", name)
    return match[1] + "_value" + match[2] if match else name + "_value"


def _roles(flow, fn, names):
    """Identify direct array indices and values written back to layout cells."""
    uses = defaultdict(set)
    for node in fn.nodes["subscript_expression"]:
        cell = flow.facts.aliases.get(node, storage(node))
        if cell not in names:
            continue
        idx = text(strip(field(node, "index")))
        stem = names[cell].rsplit("_", 1)[0]
        if flow.types.get(cell, {}).get("writable"):
            uses[idx].add("slot")
        else:
            uses[idx].add(stem + "_index")
    for node in fn.nodes["assignment_expression"]:
        dest = field(node, "left")
        source = strip(field(node, "right"))
        cell = flow.facts.aliases.get(dest, storage(dest))
        if (
            cell in names
            and source.type == "identifier"
            and text(field(node, "operator")) == "="
        ):
            uses[text(source)].add("new_" + names[cell])
    return {key: next(iter(values)) for key, values in uses.items() if len(values) == 1}


def local_names(flow, names):
    """Bind unambiguous generated locals without introducing scope collisions."""
    result = {}
    reserved = set(names.values()) | set(flow.types) | set(flow.funcs)
    for fn in flow.funcs.values():
        roles = _roles(flow, fn, names)
        proposed = {}
        for key, bindings in fn.bindings.items():
            if len(bindings) != 1 or not re.fullmatch(r"(?:index_)?v\d+", key):
                continue
            label = _loaded(_origins(flow, fn, key), names) or roles.get(key)
            if label and label not in reserved and label not in fn.ids:
                proposed[key] = label
        freq = Counter(proposed.values())
        unique = {k: v for k, v in proposed.items() if freq[v] == 1}
        if unique:
            result[fn.name] = unique
    flow.resolve.cache_clear()
    return result
