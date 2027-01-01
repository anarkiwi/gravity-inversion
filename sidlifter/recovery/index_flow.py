"""Interprocedural index provenance for generated straight-line and branched C."""

from collections import defaultdict
from dataclasses import dataclass, field as member
from functools import lru_cache
from sidlifter.recovery.layout_slices import slices
from sidlifter.recovery.traversal import (
    parse,
    field,
    text,
    branches,
    arguments,
    line,
    walk,
    guards,
)


@dataclass(frozen=True)
class Origin:
    """A reaching cell and the arithmetic applied after loading it."""

    cell: str
    change: str = ""


def moved(origins, operation):
    """Preserve projections across later additions."""
    return {
        Origin(o.cell, o.change if o.change == "projection" else operation)
        for o in origins
    }


def strip(node):
    """Peel casts and parentheses without stripping arithmetic."""
    while node and node.type in ("parenthesized_expression", "cast_expression"):
        node = node.named_children[-1]
    return node


def operator(node):
    """C operator spelling."""
    return text(field(node, "operator"))


def halves(node):
    """Identify little-endian assembly from separately loaded bytes."""
    if node.type != "binary_expression" or operator(node) not in ("|", "+"):
        return None
    left, right = strip(field(node, "left")), strip(field(node, "right"))
    for high, low in ((left, right), (right, left)):
        if (
            high.type == "binary_expression"
            and operator(high) == "<<"
            and text(field(high, "right")) in ("8", "0x8")
        ):
            return low, field(high, "left")
    return None


def definitions(fn):
    """Index local definitions with their branch contexts."""
    result = defaultdict(list)
    for kind, attr in (
        ("init_declarator", "declarator"),
        ("assignment_expression", "left"),
        ("update_expression", "argument"),
    ):
        for node in fn.nodes[kind]:
            name = text(field(node, attr))
            if name in fn.bindings:
                result[name].append(
                    (node.end_byte, dict(branches(node, fn.body)), node)
                )
    for defs in result.values():
        defs.sort(key=lambda item: item[0], reverse=True)
    return result


def reaching(defs, fn, node):
    """Keep alternative reaching assignments up to a dominating definition."""
    path = dict(branches(node, fn.body))
    for end, guard, assign in defs:
        if end > node.start_byte or any(path.get(k, v) != v for k, v in guard.items()):
            continue
        yield assign
        if guard.items() <= path.items():
            return


def value_of(node):
    """An initializer, assignment, or an in-place update."""
    return field(node, "right") or field(node, "value") or field(node, "argument")


def storage(node):
    """Storage identity independent of lane number."""
    return text(
        field(node, "argument") if node.type == "subscript_expression" else node
    )


@dataclass
class Accesses:
    """Storage and access facts for one translation unit."""

    words: set = member(default_factory=set)
    slots: defaultdict = member(default_factory=lambda: defaultdict(set))
    outputs: defaultdict = member(default_factory=lambda: defaultdict(set))
    formal: defaultdict = member(default_factory=lambda: defaultdict(set))
    instances: defaultdict = member(default_factory=lambda: defaultdict(set))
    field_reads: defaultdict = member(default_factory=lambda: defaultdict(list))
    reads: list = member(default_factory=list)


@dataclass
class Evidence:
    """Index, access and storage summaries."""

    types: dict
    funcs: dict
    aliases: dict
    writes: defaultdict = member(default_factory=lambda: defaultdict(list))
    sites: Accesses = member(default_factory=Accesses)
    stores: defaultdict = member(default_factory=lambda: defaultdict(list))


class Flow:
    """Follow copies, arguments and returns, stopping at persistent storage."""

    def __init__(self, source, types, header):
        self.types = types
        self.funcs = parse(source.replace("CGEN_STORAGE", " " * 12).encode())[1]
        self.defs = {f.name: definitions(f) for f in self.funcs.values()}
        self.actual = defaultdict(list)
        self.active = set()
        self.facts = Evidence(types, self.funcs, slices(self.funcs, types, header))
        self.resolve = lru_cache(None)(self._resolve)
        for fn in self.funcs.values():
            for call in fn.nodes["call_expression"]:
                dest = self.funcs.get(text(field(call, "function")))
                if dest:
                    for param, arg in zip(dest.params, arguments(call)):
                        self.actual[dest.name, param].append((fn, arg))

    def local(self, fn, node):
        """Combine reaching local definitions or incoming parameter values."""
        key = text(node)
        result = set()
        for assign in reaching(self.defs[fn.name][key], fn, node):
            result.update(self.assigned(fn, assign))
        if key in fn.params and not any(
            end <= node.start_byte and not guard
            for end, guard, _ in self.defs[fn.name][key]
        ):
            for caller, arg in self.actual[fn.name, key]:
                result.update(self.resolve(caller, arg))
        return result

    def assigned(self, fn, assign):
        """Include the implicit read in increments and compound assignments."""
        origins = self.resolve(fn, value_of(assign))
        if assign.type == "update_expression":
            return moved(origins, "step")
        if assign.type == "assignment_expression" and operator(assign) in ("+=", "-="):
            return moved(self.resolve(fn, field(assign, "left")), "step")
        return origins

    def _resolve(self, fn, node):
        """Break recursive summaries at the cycle edge."""
        node = strip(node)
        if not node or node in self.active:
            return frozenset()
        self.active.add(node)
        try:
            return frozenset(self.expression(fn, node))
        finally:
            self.active.remove(node)

    def expression(self, fn, node):
        """Abstract value origins, excluding predicates and lookup addresses."""
        if node.type == "identifier" and text(node) in fn.bindings:
            return self.local(fn, node)
        if node.type in ("identifier", "subscript_expression"):
            name = self.facts.aliases.get(node, storage(node))
            return {Origin(name)} if name in self.types else set()
        return self.composite(fn, node)

    def composite(self, fn, node):
        """Evaluate operators after resolving references."""
        if node.type == "call_expression":
            callee = self.funcs.get(text(field(node, "function")))
            if not callee:
                return set()
            return {
                o
                for ret in callee.nodes["return_statement"]
                if ret.named_children
                for o in self.resolve(callee, ret.named_children[0])
            }
        if node.type == "conditional_expression":
            return self.resolve(fn, field(node, "consequence")) | self.resolve(
                fn, field(node, "alternative")
            )
        if node.type == "binary_expression":
            return self.binary(fn, node)
        if node.type == "update_expression":
            return self.assigned(fn, node)
        return set()

    def binary(self, fn, node):
        """Retain the ordered address pair as a single index origin."""
        pair = halves(node)
        if pair:
            lo, hi = [self.resolve(fn, x) for x in pair]
            a, b = map(strip, pair)
            if (
                a.type == b.type == "subscript_expression"
                and storage(a) == storage(b)
                and all(field(x, "index").type == "number_literal" for x in (a, b))
            ):
                return {Origin(text(a) + "|" + text(b))}
            if (
                b.type == "subscript_expression"
                and field(b, "index").type == "number_literal"
                and a.type != "subscript_expression"
            ):
                hi = {Origin(text(b))}
            return {
                Origin(a.cell + "|" + b.cell)
                for a in lo
                for b in hi
                if not a.change and not b.change
            }
        op = operator(node)
        left = self.resolve(fn, field(node, "left"))
        right = self.resolve(fn, field(node, "right"))
        if op in ("+", "-"):
            if text(strip(field(node, "right"))) == "0" or (
                op == "-" and text(field(node, "right")).endswith("_ORG")
            ):
                return left
            return moved(left | (right if op == "+" else set()), "step")
        if op in ("&", "|", "^", ">>", "<<", "*", "/", "%"):
            return moved(left | right, "projection")
        return set()

    def collect(self):
        """Collect direct storage updates and the indices of all reads."""
        for fn in self.funcs.values():
            self.collect_slots(fn)
            self.collect_stores(fn)
            self.collect_reads(fn)
            self.collect_words(fn)
            self.collect_accessors(fn)
        self.resolve.cache_clear()
        return self.facts

    def collect_slots(self, fn):
        """Collect slots in one function."""
        for expr in fn.nodes["binary_expression"]:
            parts = halves(expr)
            if parts:
                a, b = map(strip, parts)
                if a.type == b.type == "subscript_expression" and text(
                    field(a, "index")
                ) == text(field(b, "index")):
                    slot = field(a, "index")
                    if slot.type == "number_literal":
                        self.facts.sites.instances[
                            fn.name, storage(a) + "|" + storage(b)
                        ].add(text(slot))

    def collect_stores(self, fn):
        """Collect stores in one function."""
        for kind, attr in (
            ("assignment_expression", "left"),
            ("update_expression", "argument"),
        ):
            for node in fn.nodes[kind]:
                dest = field(node, attr)
                name = self.facts.aliases.get(dest, storage(dest))
                if name in self.types and name not in fn.bindings:
                    value = self.assigned(fn, node)
                    self.facts.stores[name].append((line(node), value))
                    self.facts.writes[name].append(
                        {
                            "line": line(node),
                            "function": fn.name,
                            "expression": text(node),
                            "guards": guards(node, fn.body),
                            "origins": sorted({o.cell for o in value}),
                        }
                    )
                    if (
                        dest.type == "subscript_expression"
                        and field(dest, "index").type == "number_literal"
                    ):
                        self.facts.sites.slots[text(dest)].update(
                            o.cell for o in value if not o.change
                        )

    def collect_reads(self, fn):
        """Collect reads in one function."""
        for node in fn.nodes["subscript_expression"]:
            if (
                node == field(node.parent, "left")
                and node.parent.type == "assignment_expression"
            ):
                continue
            name = self.facts.aliases.get(node, storage(node))
            if name in self.types:
                index = field(node, "index")
                uses = self.resolve(fn, index)
                self.facts.sites.reads.append((name, line(node), uses))
                self.facts.sites.field_reads[name].append(
                    {
                        "function": fn.name,
                        "line": line(node),
                        "address": text(index),
                        "guards": guards(node, fn.body),
                    }
                )
                for o in uses:
                    if o.cell.count("|") == 1:
                        self.facts.sites.instances[name].update(
                            self.facts.sites.instances.get((fn.name, o.cell), ())
                        )
                if text(index) in fn.params:
                    self.facts.sites.formal[name].add((fn.name, text(index)))
                parent = node.parent
                if parent.type == "argument_list":
                    key = (
                        fn.name,
                        text(field(parent.parent, "function")),
                        parent.named_children.index(node),
                        text(index),
                    )
                    self.facts.sites.outputs[key].add(name)

    def collect_words(self, fn):
        """Collect words in one function."""
        for node in fn.nodes["binary_expression"]:
            pair = halves(node)
            if pair:
                values = []
                for part in pair:
                    part = strip(part)
                    if text(part) in self.facts.sites.slots:
                        values.append({text(part)})
                    else:
                        values.append(
                            {o.cell for o in self.resolve(fn, part) if not o.change}
                        )
                self.facts.sites.words.update(
                    (a, b) for a in values[0] for b in values[1] if a != b
                )

    def collect_accessors(self, fn):
        """Collect accessors in one function."""
        for call in fn.nodes["call_expression"]:
            name = text(field(call, "function"))
            if name == "CGEN_IX" or name.startswith("rdC") and name[3:].isdigit():
                origins = set()
                for arg in arguments(call)[1 if name == "CGEN_IX" else 0 :]:
                    origins.update(self.resolve(fn, arg))
                self.facts.sites.reads.append((None, line(call), origins))


def must_store(block, cell):
    """Prove the cell is assigned on every normal exit of a straight-line helper."""
    if block.type != "compound_statement":
        return False
    for stmt in block.named_children:
        if stmt.type == "expression_statement":
            expr = stmt.named_children[0]
            if (
                expr.type == "assignment_expression"
                and text(field(expr, "left")) == cell
                and operator(expr) == "="
            ):
                return True
        if stmt.type == "if_statement":
            for branch in stmt.named_children[1:]:
                arm = (
                    branch.named_children[0] if branch.type == "else_clause" else branch
                )
                if any(
                    x.type == "return_statement" for x in walk(arm)
                ) and not must_store(arm, cell):
                    return False
        elif stmt.type in (
            "return_statement",
            "goto_statement",
            "switch_statement",
            "while_statement",
            "for_statement",
            "do_statement",
            "labeled_statement",
        ):
            return False
    return False


def transient(flow, cell):
    """A definite producer before each use makes a scalar an intermediate."""
    if flow.types[cell]["kind"] != "scalar":
        return False
    producers = {
        f.name
        for f in flow.funcs.values()
        if cell in f.writes and must_store(f.body, cell)
    }
    if not producers:
        return False
    for fn in flow.funcs.values():
        if cell not in fn.ids:
            continue
        calls = [
            n
            for n in fn.nodes["call_expression"]
            if text(field(n, "function")) in producers
            and n.parent.type == "expression_statement"
            and n.parent.parent == fn.body
        ]
        for use in fn.ids[cell]:
            if field(use.parent, "left") == use and operator(use.parent) == "=":
                continue
            if (
                not any(call.end_byte < use.start_byte for call in calls)
                or fn.nodes["goto_statement"]
            ):
                return False
    return True
