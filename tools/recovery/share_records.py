"""Consolidate command handlers with the same typed operations and byte grammar."""

from collections import defaultdict
from pathlib import Path
import json
import subprocess
import sys
from tqdm import tqdm
from csyntax import addressed, defines, integer, names as mentioned, numbered, tokens
from recovery.layout_types import integers, pointer
from recovery.spelling import lane_array
from recovery.traversal import field, parse, text, walk, line


def byte_view(view):
    """Whether a macro's place is a constant offset in a data block, read as bytes."""
    return bool(
        view
        and view.cast
        and view.cast.type == "uint8_t"
        and view.offset is not None
        and numbered(view.base, "B")
    )


def mentions(source, name):
    """How often C text names an identifier."""
    return sum(token.name == name for token in tokens(source))


def variables(root):
    """``{name: extent, None of a scalar}`` of the bytes C defines with a value."""
    found = {}
    for node in root.named_children:
        if node.type != "declaration" or text(node.children[0]) != "uint8_t":
            continue
        for decl in node.children_by_field_name("declarator"):
            place = field(decl, "declarator")
            if decl.type == "init_declarator" and place.type == "array_declarator":
                extent = integer(text(field(place, "size")))
                found[text(field(place, "declarator"))] = extent
            elif decl.type == "init_declarator":
                found[text(place)] = None
    return found


def cells(root):
    """The scalar state bytes the lifter names by address: ``S_12``."""
    return [k for k, n in variables(root).items() if n is None and addressed(k, "S")]


def views(header):
    """Only constant byte views and small int origins are safe call arguments."""
    result = {}
    values = integers(header)
    for key, body in defines(header).items():
        if byte_view(view := pointer(body)):
            result[key] = "const " * view.cast.const + "uint8_t *"
            if values.get(key + "_ORG", 32768) <= 32767:
                result[key + "_ORG"] = "int"
    return result


def role(node, types):
    """Keep command predicates, field offsets and arithmetic literals exact."""
    token = text(node)
    if node.type == "identifier" and token in types:
        if token.endswith("_ORG"):
            return "origin"
        if (
            field(node.parent, "argument") == node
            and node.parent.type == "subscript_expression"
        ):
            return "payload" if types[token].startswith("const") else "destination"
    if node.type == "number_literal" and integer(token) is not None:
        parent = node.parent
        if parent.type == "argument_list":
            callee = text(field(parent.parent, "function"))
            if callee == "trap":
                return "fault"
            if callee.startswith("SID_V_"):
                return "lane"
        if parent.type == "subscript_expression" and lane_array(
            text(field(parent, "argument"))
        ):
            return "lane"
    return None


def pattern(fn, types):
    """Canonical syntax plus ordered bindings for each adjustable operand."""
    names = {key: i for i, key in enumerate(fn.bindings)}
    slots = {}
    sites = defaultdict(list)

    def key(n):
        if n.children:
            return (n.type, tuple(key(c) for c in n.children))
        value = text(n)
        if n.type == "identifier" and value in names:
            return ("local", names[value])
        if kind := role(n, types):
            slot = slots.setdefault((kind, value), len(slots))
            sites[slot].append(n)
            return (kind, slot)
        return (n.type, value)

    tree = key(fn.body)
    return tree, tuple(slots), sites


def eligible(fn):
    """Exclude functions with private storage or context-sensitive macros."""
    head = f"static void {fn.name}(uint8_t {{}}, uint16_t {{}}) "
    if len(fn.params) != 2 or text(fn.body.parent).split("{", 1)[0] != head.format(
        *fn.params
    ):
        return False
    if any(
        n.type.startswith("preproc")
        or n.type == "storage_class_specifier"
        or text(n) in ("__func__", "__LINE__", "__COUNTER__")
        for n in walk(fn.body)
    ):
        return False
    return any(
        text(field(n, "condition")) == "(" + fn.params[0] + ")"
        for n in fn.nodes["switch_statement"]
    )


def groups(functions, types):
    """Group direct static dispatches reading operands relative to a record pointer."""
    buckets = defaultdict(list)
    for fn in functions.values():
        if (
            not eligible(fn)
            or not fn.nodes["switch_statement"]
            or len(fn.params) != 2
            or any(len(bind) != 1 for bind in fn.bindings.values())
        ):
            continue
        if [text(field(fn.bindings[p][0], "type")) for p in fn.params] != [
            "uint8_t",
            "uint16_t",
        ]:
            continue
        if not fn.reads[fn.params[1]]:
            continue
        tree, slots, sites = pattern(fn, types)
        if any(kind == "payload" for kind, _ in slots):
            buckets[tree].append((fn, slots, sites))
    return [g for g in buckets.values() if len(g) > 1]


def fault_name(node, fallback):
    """Describe a trap by the enclosing opcode test where possible."""
    while node:
        if node.type == "case_statement":
            value = text(field(node, "value"))
            if value:
                return "fault_" + value.lower().removeprefix("0x")
        if node.type == "if_statement":
            test = field(node, "condition").named_children[0]
            left, right = (field(test, side) for side in ("left", "right"))
            if (
                text(field(test, "operator")) == "=="
                and not left.child_count
                and integer(text(right)) is not None
                and text(right).startswith("0x")
            ):
                return "fault_" + text(right).lower().removeprefix("0x")
        node = node.parent
    return fallback


def columns(group):
    """Use one parameter for each differing role and keep shared operands literal."""
    labels = defaultdict(int)
    order = ["lane", "payload", "origin", "destination", "fault"]
    first = group[0][1]
    for i in sorted(range(len(first)), key=lambda j: order.index(first[j][0])):
        kind, value = first[i]
        if all(slots[i][1] == value for _, slots, _ in group):
            continue
        labels[kind] += 1
        name = kind if labels[kind] == 1 else f"{kind}_{labels[kind]}"
        if kind == "fault":
            name = fault_name(group[0][2][i][0], name)
        yield i, name, {
            "lane": "int",
            "origin": "int",
            "payload": "const uint8_t *",
            "destination": "uint8_t *",
            "fault": "uint16_t",
        }[kind]


def splice(source, edits, start=0):
    """Apply nonoverlapping edits with original byte offsets."""
    out = []
    last = start
    for left, right, code in sorted(edits):
        if left < last:
            raise ValueError("overlapping edits")
        out.extend((source[last - start : left - start], code))
        last = right
    return "".join(out) + source[last - start :]


def definition(group, params, name):
    """Generate the shared handler using the first member's local declarations."""
    fn, _, sites = group[0]
    edits = []
    args = ["uint8_t opcode", "uint16_t base"]
    for idx, key, kind in params:
        args.append(f"{kind} {key}")
        edits.extend((n.start_byte, n.end_byte, key) for n in sites[idx])
    for old, new in zip(fn.params, ("opcode", "base")):
        edits.extend(
            (n.start_byte, n.end_byte, new)
            for n in fn.ids[old]
            if n.start_byte >= fn.body.start_byte
        )
    body = splice(text(fn.body), edits, fn.body.start_byte)
    return f"__attribute__((always_inline)) static inline void {name}({', '.join(args)}) {body}"


def references(root, names):
    """Reject address-taking, indirect references, and unparsed uses."""
    refs = defaultdict(list)
    for node in walk(root):
        if node.type != "identifier" or text(node) not in names:
            continue
        parent = node.parent
        if (
            parent.type == "function_declarator"
            and parent.parent.type == "function_definition"
        ):
            continue
        if parent.type == "function_declarator" and parent.parent.type == "declaration":
            refs[text(node)].append(parent.parent)
        elif parent.type == "call_expression" and field(parent, "function") == node:
            refs[text(node)].append(parent)
        else:
            return None
    return refs


def merge(root, group, name):
    """Replace direct calls, preserving every operand and lane-specific fault code."""
    params = list(columns(group))
    source = text(root)
    new = {name, "opcode", "base", *(x[1] for x in params)}
    if len({p[1] for p in params}) != len(params) or new & mentioned(source):
        return []
    refs = references(root, {f.name for f, _, _ in group})
    if not refs:
        return []
    edits = []
    anchor = group[0][0].body.parent
    for fn, slots, _ in group:
        nodes = refs[fn.name]
        if mentions(source, fn.name) != len(nodes) + 1:
            return []
        body = fn.body.parent
        new = definition(group, params, name) if body == anchor else ""
        edits.append(
            (
                body.start_byte,
                body.end_byte
                + int(not new and source[body.end_byte : body.end_byte + 1] == "\n"),
                new,
            )
        )
        for node in nodes:
            repl = ""
            if node.type == "call_expression":
                if node.start_byte < anchor.end_byte:
                    return []
                actual = list(map(text, field(node, "arguments").named_children))
                actual.extend(slots[i][1] for i, _, _ in params)
                repl = f"{name}({', '.join(actual)})"
            elif (
                not text(node).startswith("static void ")
                or len(node.children_by_field_name("declarator")) != 1
            ):
                return []
            edits.append(
                (
                    node.start_byte,
                    node.end_byte
                    + int(
                        not repl and source[node.end_byte : node.end_byte + 1] == "\n"
                    ),
                    repl,
                )
            )
    return edits


def handler_name(fn):
    """Identify the command family by the actual switch tags."""
    tags = [
        text(field(n, "value")) for n in fn.nodes["case_statement"] if field(n, "value")
    ]
    prefixes = {
        x[2].lower() for x in tags if len(x) == 4 and x.startswith("0x") and integer(x)
    }
    if len(prefixes) == 1:
        return "decode_" + prefixes.pop() + "_commands"
    return "decode_tags_" + "_".join(x.lower().removeprefix("0x") for x in tags)


def transform(data, header):
    """Only share definitions within the same translation unit."""
    root, functions = parse(data)
    edits = []
    report = {}
    for group in groups(functions, views(header)):
        name = handler_name(group[0][0])
        if name in report or not data.isascii():
            continue
        changes = merge(root, group, name)
        if changes:
            edits.extend(changes)
            report[name] = [
                {
                    "member": fn.name,
                    "line": line(fn.body),
                    "bindings": dict(
                        (key, slots[i][1]) for i, key, _ in columns(group)
                    ),
                }
                for fn, slots, _ in group
            ]
    if not edits:
        return data, report
    output = splice(data.decode(), edits)
    ranges = [
        f"--lines={i}:{i}"
        for i, s in enumerate(output.splitlines(), 1)
        if any(name + "(" in s for name in report)
    ]
    formatted = subprocess.run(
        ["clang-format", "--style=LLVM", *ranges],
        input=output.encode(),
        stdout=subprocess.PIPE,
        check=True,
    )
    return formatted.stdout, report


def run(root, dest):
    """Preserve all cases for paired measurement."""
    dest.mkdir()
    cases = json.loads((root / "results.json").read_text())
    found = {}
    for key in tqdm(cases, unit="lift"):
        src = root / key
        target = dest / key
        target.mkdir()
        (target / "lift.h").symlink_to((src / "lift.h").resolve())
        data, found[key] = transform(
            (src / "lift.c").read_bytes(), (src / "lift.h").read_text()
        )
        (target / "lift.c").write_bytes(data)
    (dest / "groups.json").write_text(json.dumps(found, indent=2))


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
