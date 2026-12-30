"""Name addressable fields inside a shared byte array without splitting aliases."""

import re
from bisect import bisect_left
from collections import defaultdict

from tree_sitter import Query, QueryCursor

from csyntax import C, PARSER, field, integer, text

_ELEMENTS = Query(
    C,
    """(subscript_expression argument: [
        (identifier) @array
        (field_expression argument: (identifier) @owner field: (field_identifier) @array)
    ] index: (_) @index) @element""",
)
_DECL = re.compile(r"^extern ((?:const )?uint8_t) (\w+)\[\];$", re.M)
_STATE = "extern struct mlir_state mlir_state;"
_VIEW = re.compile(r'"tables:(\d+)"')


def _bare(node):
    while node.type == "parenthesized_expression":
        node = node.named_children[0]
    return node


def _offset(node):
    """An index of the form (uint16_t)(selector + positive offset)."""
    node = _bare(node)
    if node.type == "cast_expression" and text(field(node, "type")) == "uint16_t":
        node = _bare(field(node, "value"))
    if node.type != "binary_expression" or text(field(node, "operator")) != "+":
        return None
    left, right = map(_bare, node.named_children)
    if left.type == "number_literal":
        left, right = right, left
    if left.type != "identifier" or right.type != "number_literal":
        return None
    return text(left), integer(text(right).rstrip("uU"))


def _references(code, mapping, info):
    """Require an unwrapped byte index proved by the lift for this operation."""
    declared = {m[2] for m in _DECL.finditer(code.decode())}
    members = (
        set(info.get("state", {}).get("members", ()))
        if _STATE.encode() in code
        else set()
    )
    for _, match in QueryCursor(_ELEMENTS).matches(PARSER.parse(code).root_node):
        name, node = text(match["array"][0]), match["element"][0]
        if "owner" in match:
            if text(match["owner"][0]) != "mlir_state" or name not in members:
                continue
        elif name not in declared:
            continue
        bounds = info["memory"].get(name)
        if not bounds or any(
            name in info.get(k, {}) for k in ("strides", "indices", "windows")
        ):
            continue
        selector, offset = _offset(match["index"][0]) or (None, None)
        if not offset or offset > bounds[1] - bounds[0]:
            continue
        address = bounds[0] + offset
        for loc in mapping.get(node.start_point.row + 1, ()):
            if not (tag := _VIEW.match(loc)):
                continue
            proof = info["slices"].get(int(tag[1]))
            if proof and proof[0] == address:
                yield (name, offset, address), node, selector, proof[1]
                break


def _symbol(address, runs, tables):
    for t in tables:
        if address == t.address and all(
            i in t.places for a, b in runs for i in range(a, b + 1)
        ):
            return t.name
    return None


def _groups(units, info):
    groups = defaultdict(list)
    for key, src in units.items():
        for ref, node, index, runs in _references(
            src.encode(), info["source_maps"].get(key, {}), info
        ):
            groups[ref].append((key, node, index, runs))
    return groups


def _subscripts(source, changes):
    src, last, parts = source.encode(), 0, []
    for start, end, replacement in sorted(changes):
        parts.extend((src[last:start], replacement.encode()))
        last = end
    return (b"".join(parts) + src[last:]).decode()


def _declarations(aliases, needed, members):
    declarations = defaultdict(list)
    for name in sorted(needed):
        array, offset = aliases[name]
        root = "mlir_state" if array in members else array
        field_name = f"mlir_state.{array}" if array in members else array
        declarations[root].append(f"*const {name} = {field_name} + {offset}u;")
    return declarations


def _rewrite(src, mapping, declarations):
    inserted = []
    lines = []
    for i, line in enumerate(src.splitlines(keepends=True), 1):
        lines.append(line)
        if line.rstrip() == _STATE:
            typ, root = "uint8_t", "mlir_state"
        elif match := _DECL.fullmatch(line.rstrip()):
            typ, root = match.groups()
        else:
            continue
        for decl in declarations[root]:
            lines.append(f"static {typ} {decl}\n")
            inserted.append(i)
    adjusted = {i + bisect_left(inserted, i): loc for i, loc in mapping.items()}
    return "".join(lines), adjusted


def apply(units, info, tables, taken):
    """Spell verified subarrays as aliasing C pointers, preserving line maps."""
    if not info.get("slices"):
        return
    groups = _groups(units, info)
    needed = defaultdict(set)
    edits = defaultdict(list)
    aliases = {}
    for (array, offset, address), uses in groups.items():
        runs = {run for _, _, _, spans in uses for run in spans}
        alias = _symbol(address, runs, tables) or f"{array}_at{offset:04x}"
        if alias in taken or not re.fullmatch("[A-Za-z][A-Za-z0-9_]*", alias):
            continue
        aliases[alias] = array, offset
        taken.add(alias)
        for key, node, index, _ in uses:
            needed[key].add(alias)
            edits[key].append((node.start_byte, node.end_byte, f"{alias}[{index}]"))
    if not aliases:
        return
    for key, changes in edits.items():
        mapping = info["source_maps"][key]
        units[key], info["source_maps"][key] = _rewrite(
            _subscripts(units[key], changes),
            mapping,
            _declarations(
                aliases, needed[key], info.get("state", {}).get("members", ())
            ),
        )
    info["field_aliases"] = aliases
    for entry in info.get("layout", ()):
        if entry["name"] in aliases:
            entry["used"] = True
