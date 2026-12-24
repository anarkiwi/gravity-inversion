"""Share closed command prefixes without moving their dispatcher exits."""

from collections import defaultdict
from dataclasses import dataclass, field as factory
import re
import subprocess
from tree_sitter import Node
from recovery.traversal import Function, field, line, parse, text
from recovery.share_records import role, splice, views

EXITS = {
    "goto_statement",
    "labeled_statement",
    "continue_statement",
    "break_statement",
    "return_statement",
    "switch_statement",
    "case_statement",
    "pointer_expression",
    "storage_class_specifier",
    "type_qualifier",
    "asm_statement",
    "string_literal",
    "comment",
}
TYPES = {
    "payload": "const uint8_t *",
    "destination": "uint8_t *",
    "lane": "int",
    "origin": "int",
    "fault": "uint16_t",
    "state": "uint8_t *",
}


@dataclass
class Arm:
    """The local bindings and adjustable operands of a single case."""

    fn: Function
    block: Node
    locals: dict = factory(default_factory=dict)
    slots: dict = factory(default_factory=dict)
    sites: list = factory(default_factory=list)

    def identify(self, n, types):
        """Keep equal operands tied, including repeated field and lane uses."""
        token = text(n)
        if (
            n.type in EXITS
            or n.type.startswith("preproc")
            or token in {"__func__", "__LINE__", "__COUNTER__"}
        ):
            raise ValueError
        if n.children:
            return (n.type, tuple(self.identify(c, types) for c in n.children))
        if n.type == "identifier" and token in self.fn.bindings:
            return self.local(n, token)
        kind = role(n, types)
        if n.type == "identifier" and types.get(token) == "state":
            kind = "state"
        if kind:
            return self.slot(n, kind)
        return n.type, token

    def local(self, n, token):
        """Capture only stable by-value scalar parameters."""
        bindings = self.fn.bindings[token]
        if len(bindings) != 1:
            raise ValueError
        decl = bindings[0]
        if self.block.start_byte <= decl.start_byte < self.block.end_byte:
            return "local", self.locals.setdefault(token, len(self.locals))
        kind = text(field(decl, "type"))
        if (
            decl.type != "parameter_declaration"
            or kind not in ("uint8_t", "uint16_t")
            or self.fn.writes[token]
            or text(decl) != kind + " " + token
        ):
            raise ValueError
        return self.slot(n, kind)

    def slot(self, n, kind):
        """Record substitutions by source position."""
        idx = self.slots.setdefault((kind, text(n)), len(self.slots))
        self.sites.append((n, idx))
        return kind, idx

    def closed(self, end):
        """No definition may escape to the unshared continuation."""
        return all(all(i.end_byte <= end for i in self.fn.ids[v]) for v in self.locals)


def prefixes(fn, case, types, trie):
    """Yield complete statement boundaries with no outgoing local values."""
    tag = text(field(case, "value"))
    if not re.fullmatch(r"0x[0-9a-fA-F]+|[0-9]+", tag) or len(case.named_children) != 2:
        return
    block = case.named_children[-1]
    if block.type != "compound_statement":
        return
    arm = Arm(fn, block)
    key = 0
    for stmt in block.named_children:
        try:
            edge = (key, arm.identify(stmt, types))
            key = trie.setdefault(edge, len(trie) + 1)
        except ValueError:
            break
        if arm.closed(stmt.end_byte):
            yield (tag, key), (arm, stmt, tuple(arm.slots))


def parameters(group):
    """Pass only varying operands and explicit live inputs."""
    counts = defaultdict(int)
    labels = {"uint16_t": "base", "uint8_t": "input"}
    params = {}
    for i, (kind, value) in enumerate(group[0][2]):
        if kind in TYPES and all(row[2][i][1] == value for row in group):
            continue
        counts[kind] += 1
        name = labels.get(kind, kind) + (
            "_" + str(counts[kind]) if counts[kind] > 1 else ""
        )
        params[i] = (TYPES.get(kind, kind), name)
    return params


def render(source, group, name):
    """Substitute typed formals in the first body and bind each call separately."""
    params = parameters(group)
    arm, last, _ = group[0]
    start = arm.block.named_children[0].start_byte
    end = last.end_byte
    edits = []
    for node, i in arm.sites:
        if node.start_byte < end and i in params:
            key = params[i][1]
            if key.startswith("state"):
                key = "(*" + key + ")"
            edits.append((node.start_byte, node.end_byte, key))
    body = splice(source[start:end], edits, start)
    args = ", ".join(t + " " + k for t, k in params.values()) or "void"
    helper = f"__attribute__((always_inline)) static inline void {name}({args}) {{\n{body}\n}}\n"
    helper = subprocess.run(
        ["clang-format", "--style=LLVM"],
        input=helper,
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    return helper, calls_for(group, name, params), params


def wrap_call(name, values, indent):
    """Align argument continuations to the opening parenthesis in LLVM style."""
    call = name + "("
    column = indent + len(call)
    for i, value in enumerate(values):
        if i:
            if column + 2 + len(value) + 2 > 80:
                column = indent + len(name) + 1
                call += ",\n" + " " * column
            else:
                call += ", "
                column += 2
        call += value
        column += len(value)
    return call + ");"


def calls_for(group, name, params):
    """Format calls within the caller indentation."""
    calls = []
    for item, stop, slots in group:
        values = [("&" if slots[i][0] == "state" else "") + slots[i][1] for i in params]
        start = item.block.named_children[0]
        indent = start.start_point.column
        call = wrap_call(name, values, indent)
        calls.append((start.start_byte, stop.end_byte, call))
    return calls


def candidates(source, functions, types):
    """Collect matches within one translation unit."""
    trie = {}
    buckets = defaultdict(list)
    for fn in functions.values():
        for case in fn.nodes["case_statement"]:
            for key, site in prefixes(fn, case, types, trie):
                buckets[key].append(site)
    for (tag, _), group in buckets.items():
        if len({a.fn.name for a, _, _ in group}) < 2:
            continue
        name = "command_" + tag.lower().removeprefix("0x")
        if name in source:
            continue
        if (
            sum(
                stop.end_point.row - arm.block.named_children[0].start_point.row
                for arm, stop, _ in group
            )
            <= 0
        ):
            continue
        helper, calls, params = render(source, group, name)
        if any(
            re.search(r"\b" + key + r"\b", source[calls[0][0] : calls[0][1]])
            for _, key in params.values()
        ):
            continue
        gain = sum(source[l:r].count("\n") for l, r, _ in calls) - helper.count("\n")
        gain -= sum(c.count("\n") for _, _, c in calls)
        if gain > 0:
            yield gain, name, helper, calls, group, params


def transform(data, header):
    """Select disjoint extractions and retain the original case delimiters."""
    if not data.isascii():
        return data, {}
    source = data.decode()
    _, functions = parse(data)
    types = views(header)
    types.update(
        dict.fromkeys(re.findall(r"^uint8_t (S_[A-F0-9]+) = ", source, re.M), "state")
    )
    edits = []
    report = {}
    taken = set()
    for gain, name, helper, calls, group, params in sorted(
        candidates(source, functions, types), key=lambda x: -x[0]
    ):
        if name in report or any(l in taken for l, _, _ in calls):
            continue
        anchor = group[0][0].fn.body.parent.start_byte
        edits.append((anchor, anchor, helper))
        edits.extend(calls)
        taken.update(l for l, _, _ in calls)
        report[name] = {
            "lines_saved": gain,
            "parameters": list(params.values()),
            "sites": [
                [arm.fn.name, line(arm.block), line(stop)] for arm, stop, _ in group
            ],
        }
    return splice(source, edits).encode(), report
