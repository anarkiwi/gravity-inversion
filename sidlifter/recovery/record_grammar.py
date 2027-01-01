"""Compare generated decoder bodies and list their guarded consumption sites."""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from tqdm import tqdm
from sidlifter.recovery.traversal import field, guards, line, parse, reader, text, walk


def canonical(fn):
    """Normalize local bindings and external storage slots, retaining direct calls."""
    names = {key: ("local", i) for i, key in enumerate(fn.bindings)}
    names[fn.name] = ("decoder", 0)
    slots = {}

    def key(node):
        if node.type == "identifier":
            token = text(node)
            if token in names:
                return names[token]
            if node == field(node.parent, "function"):
                return ("callee", token)
            return ("slot", slots.setdefault(token, len(slots)))
        if not node.children:
            return (node.type, text(node))
        return (node.type, tuple(key(c) for c in node.children if c.type != "comment"))

    return key(fn.body.parent), list(slots)


def event(node):
    """Classify a source site by its effect on the named cursor."""
    if reader(node, "cursor"):
        return "field"
    if node.type == "call_expression":
        return "call"
    if node.type in ("return_statement", "break_statement", "continue_statement"):
        return node.type.removesuffix("_statement")
    if node.type == "init_declarator" and text(field(node, "declarator")) == "cursor":
        return "load"
    if node.type == "update_expression" and text(field(node, "argument")) == "cursor":
        return "step"
    return assignment(node) if node.type == "assignment_expression" else None


def assignment(node):
    """Distinguish a fetched redirect from a returned decoder position."""
    dest = text(field(node, "left"))
    rhs = field(node, "right")
    if dest == "cursor":
        if reader(rhs, "cursor"):
            return "redirect"
        return "returned_position" if rhs.type == "call_expression" else "step"
    if dest.startswith("stream_pos_"):
        return (
            "writeback"
            if any(text(n) == "cursor" for n in walk(rhs))
            else "set_position"
        )
    return None


def describe(fn):
    """Include lexical guards and source locations without unrolling loops."""
    tree, slots = canonical(fn)
    sites = [
        {"kind": kind, "line": line(n), "guards": guards(n, fn.body), "source": text(n)}
        for n in walk(fn.body)
        if (kind := event(n))
    ]
    return {
        "shape": sha256(json.dumps(tree).encode()).hexdigest(),
        "bindings": slots,
        "sites": sites,
    }


def report(root):
    """Compare full syntax trees across all cases in a frozen manifest."""
    cases = json.loads((root / "results.json").read_text())
    decoders = {}
    shapes = defaultdict(list)
    for case in tqdm(sorted(cases), unit="lift"):
        _, funcs = parse((root / case / "lift.c").read_bytes())
        for name, fn in funcs.items():
            if name.startswith("decode_") or name == "consume_commands":
                row = describe(fn)
                key = f"{case}/{name}"
                decoders[key] = row
                shapes[row["shape"]].append(key)
    return {"lifts": len(cases), "decoders": decoders, "shapes": dict(shapes)}


if __name__ == "__main__":
    print(json.dumps(report(Path(sys.argv[1])), indent=2))
