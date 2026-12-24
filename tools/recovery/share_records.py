"""Consolidate command handlers with the same typed operations and byte grammar."""

from collections import defaultdict
from pathlib import Path
import json
import re
import subprocess
import sys
from tqdm import tqdm
from recovery.traversal import field, parse, text, walk, line


def views(header):
    """Only constant byte views and small int origins are safe call arguments."""
    result = {}
    for key, qual in re.findall(
        r"^#define (\w+) \(\((const )?uint8_t \*\)\(B\d+ \+ \d+\)\)$", header, re.M
    ):
        result[key] = qual + "uint8_t *"
    for key, value in re.findall(
        r"^#define (\w+)_ORG (0x[0-9A-Fa-f]+|[0-9]+)$", header, re.M
    ):
        if key in result and int(value, 0) <= 32767:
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
    if node.type == "number_literal" and re.fullmatch(r"0x[\da-fA-F]+|\d+", token):
        parent = node.parent
        if parent.type == "argument_list":
            callee = text(field(parent.parent, "function"))
            if callee == "trap":
                return "fault"
            if callee.startswith("SID_V_"):
                return "lane"
        if parent.type == "subscript_expression" and re.fullmatch(
            r"V\d+_f[\dA-F]+", text(field(parent, "argument"))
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
    if not re.fullmatch(
        r"static void \w+\(uint8_t \w+, uint16_t \w+\) ",
        text(fn.body.parent).split("{", 1)[0],
    ):
        return False
    if re.search(r"\b(static|extern|__func__|__LINE__|__COUNTER__)\b|#", text(fn.body)):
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
            test = re.fullmatch(
                r"\(\w+ == (0x[\da-fA-F]+)\)", text(field(node, "condition"))
            )
            if test:
                return "fault_" + test[1].lower().removeprefix("0x")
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
    if len({p[1] for p in params}) != len(params) or any(
        re.search(r"\b" + key + r"\b", source)
        for key in [name, "opcode", "base", *(x[1] for x in params)]
    ):
        return []
    refs = references(root, {f.name for f, _, _ in group})
    if not refs:
        return []
    edits = []
    anchor = group[0][0].body.parent
    for fn, slots, _ in group:
        nodes = refs[fn.name]
        if len(re.findall(r"\b" + fn.name + r"\b", source)) != len(nodes) + 1:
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
    prefixes = {x[2].lower() for x in tags if re.fullmatch("0x[0-9A-Fa-f]{2}", x)}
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
