"""Outline recovered stream consumers, returning the position at writeback."""

import re
from recovery.traversal import field, line, parse, text, walk

UNSAFE = {
    "goto_statement",
    "labeled_statement",
    "return_statement",
    "pointer_expression",
    "preproc_if",
    "preproc_ifdef",
    "static_assert_declaration",
}


def replace_names(source, names):
    """Substitute whole identifiers in generated code."""
    return re.sub(r"\b[a-zA-Z_]\w*\b", lambda m: names.get(m[0], m[0]), source)


def region(fn, row):
    """Locate a straight-line interval ending at a cursor store."""
    nodes = fn.body.named_children
    first = next((i for i, n in enumerate(nodes) if line(n) == row["load"]), None)
    last = next((i for i, n in enumerate(nodes) if line(n) == row["store"]), None)
    if first is None or last is None or first >= last:
        return None
    decl = field(nodes[first], "declarator")
    if not decl or text(field(decl, "declarator")) != "cursor":
        return None
    cell = field(decl, "value")
    if (
        not cell
        or cell.type != "subscript_expression"
        or field(cell, "index").type != "identifier"
    ):
        return None
    store = nodes[last].named_children[0]
    if (
        text(field(store, "left")) != text(cell)
        or text(field(store, "operator")) != "="
    ):
        return None
    if row.get("loop"):
        first = 0
    elif any(n.start_byte > store.end_byte for n in fn.ids["cursor"]):
        first += 1
        while first < last and line(nodes[first]) < min(row["reads"]):
            first += 1
    return nodes[first : last + 1], cell, field(store, "right")


def captures(fn, block):
    """Require scalar inputs, no escaped addresses and no live local outputs."""
    start, end = block[0].start_byte, block[-1].end_byte
    inputs = {}
    for stmt in block:
        for n in walk(stmt):
            if n.type in UNSAFE or n.type.startswith("preproc_"):
                return None
            if n.type != "identifier" or text(n) not in fn.bindings:
                continue
            name = text(n)
            if name in inputs:
                continue
            bindings = fn.bindings[name]
            if len(bindings) != 1:
                return None
            decl = bindings[0]
            if start <= decl.start_byte < end:
                if any(i.start_byte >= end for i in fn.ids[name]):
                    return None
            else:
                kind = text(field(decl, "type"))
                if (
                    kind not in ("uint8_t", "uint16_t")
                    or b"volatile" in decl.text
                    or (
                        name != "cursor"
                        and any(start <= w.start_byte < end for w in fn.writes[name])
                    )
                ):
                    return None
                inputs[name] = kind
    return inputs


def category(row):
    """Give the operation a name from its consumption semantics."""
    if row.get("loop"):
        return "commands"
    if any("redirect" in e for e in row["updates"]):
        return "redirected_record"
    if row["final_stride"] == 0:
        return "optional_fields"
    return "record"


def signature(fn, block, cell, row):
    """Name the lane, stream base and first fetched byte by use."""
    args = captures(fn, block)
    lane = text(field(cell, "index"))
    if args is None or lane not in args or fn.writes[lane]:
        return None
    names = {lane: "lane"}
    for node in fn.nodes["init_declarator"]:
        if not block[0].start_byte <= node.start_byte < block[-1].end_byte:
            continue
        if line(node) == min(row["reads"]):
            names[text(field(node, "declarator"))] = "tag"
    for node in fn.nodes["assignment_expression"]:
        if line(node) == min(row["reads"]) and field(node, "left").type == "identifier":
            names[text(field(node, "left"))] = "tag"
    for key, kind in args.items():
        if kind == "uint16_t" and len([k for k in args.values() if k == kind]) == 1:
            names[key] = "base"
    if any(n in fn.ids for n in names.values()):
        return None
    return args, names


def callsite(fn, block, cell, rhs, call):
    """Preserve the widened offset of a trailing lookahead."""
    end = block[-1].end_byte
    if not any(n.start_byte > end for n in fn.ids["cursor"]):
        return "uint8_t", f"{text(cell)} = {call};", end
    tail = block[-1].next_named_sibling
    if (
        not tail
        or tail.next_named_sibling
        or "next_pos" in fn.ids
        or text(rhs) != "cursor + 1"
    ):
        return None
    if (
        "uint16_t" not in text(tail)
        or text(tail).count("cursor") != 1
        or "(cursor + 1)" not in text(tail)
    ):
        return None
    follow = text(tail).replace("(cursor + 1)", "next_pos")
    return (
        "uint16_t",
        f"uint16_t next_pos = {call};\n  {text(cell)} = next_pos;\n  {follow}",
        tail.end_byte,
    )


def outline(source, fn, row):
    """Emit a decoder and its single caller."""
    bounds = region(fn, row)
    if not bounds:
        return None
    block, cell, rhs = bounds
    sig = signature(fn, block, cell, row)
    if not sig:
        return None
    args, names = sig
    name = f"decode_{category(row)}_{text(field(cell,'argument')).removeprefix('stream_pos_')}"
    if name in source:
        return None
    params = ", ".join(f"{kind} {names.get(k,k)}" for k, kind in args.items())
    if row.get("loop") and block == fn.body.named_children and list(args) == fn.params:
        definition = fn.body.parent
        if text(definition).startswith("static void "):
            return [
                (
                    definition.start_byte,
                    definition.end_byte,
                    replace_names(text(definition), names),
                )
            ]
    result = callsite(fn, block, cell, rhs, f"{name}({', '.join(args)})")
    if not result:
        return None
    kind, caller, end = result
    start = block[0].start_byte
    body = source[start : block[-1].start_byte] + f"return {text(rhs)};"
    helper = (
        "__attribute__((always_inline)) static inline "
        f"{kind} {name}({params}) {{\n  {replace_names(body,names)}\n}}\n"
    )
    return [
        (fn.body.parent.start_byte, fn.body.parent.start_byte, helper),
        (start, end, caller),
    ]


def existing(report):
    """Name leading shared-position updates and returned-position helpers."""
    for item in report["shared"]:
        for h in item["helpers"]:
            if h["stride"] > 0:
                op = "reset_nested_and_advance" if h["resets"] else "consume"
                yield h["function"], f"{op}_{h['stride']}_byte" + (
                    "s" if h["stride"] != 1 else ""
                )
    for row in report["streams"]:
        if row.get("loop"):
            yield row["function"], "consume_commands"
        for event in row["updates"]:
            if "summary" in event:
                yield event["callee"], "decode_record_payload"


def transform(data, report):
    """Only change closed intervals in ASCII generated functions."""
    if not data.isascii() or not (report["streams"] or report["shared"]):
        return data
    source = data.decode()
    _, functions = parse(data)
    edits = []
    for row in report["streams"]:
        fn = functions.get(row["function"])
        if fn and (pair := outline(source, fn, row)):
            edits.extend(pair)
    boundary = len(source)
    for start, end, body in sorted(edits, reverse=True):
        if end > boundary:
            raise ValueError("overlapping decoder intervals")
        source = source[:start] + body + source[end:]
        boundary = start
    names = {}
    for old, new in existing(report):
        if (
            old in functions
            and new not in source
            and new not in names.values()
            and text(functions[old].body.parent).startswith("static ")
        ):
            names[old] = new
    return replace_names(source, names).encode()
