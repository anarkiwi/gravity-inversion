"""Bound byte variables that are never reassigned by their definitions and guards."""

from collections import defaultdict
from functools import cache
import re

from pycparser import c_parser
from wayward_eagle.c import ints

from recovery.traversal import arguments, field, text, walk

BYTE = ints.FIXED["uint8_t"]
EVERY = frozenset(range(256))
HEAD = "".join(f"typedef int {name};\n" for name in ints.FIXED)
EXITS = ("return_statement", "break_statement", "continue_statement", "goto_statement")
ARMS = (("consequence", True), ("alternative", False))
WORD = re.compile(r"\b[A-Za-z_]\w*\b")


@cache
def expression(code):
    """Parse one C expression, or None when it is more than integer arithmetic."""
    try:
        unit = c_parser.CParser().parse(f"{HEAD}int f(void){{return ({code});}}")
    except (c_parser.ParseError, AssertionError):
        return None
    return unit.ext[-1].body.block_items[0].expr


def evaluate(code, env):
    """The value both integer models give an expression, or None."""
    tree = expression(code)
    found = {ints.value(tree, env, bits) for bits in ints.MODELS} if tree else {None}
    values = {got and got[0] for got in found}
    return values.pop() if len(values) == 1 else None


def exits(node):
    """Whether control never runs off the end of a statement."""
    while node.type == "compound_statement" and node.named_children:
        node = node.named_children[-1]
    return node.type in EXITS


def entered(node):
    """Whether a jump can enter a region other than at its start."""
    return any(
        part.type == "labeled_statement"
        or (
            part.type == "case_statement"
            and not node.start_byte <= part.parent.parent.start_byte < node.end_byte
        )
        for part in walk(node)
    )


def guards(node, body):
    """Yield each condition that decides whether a node is reached, and how.

    A node inside an arm is reached under the arm's condition, and a node
    after a branch that always leaves is reached under its negation. A region
    that a label or an outer case lets control enter decides nothing: an arm,
    or the statements from such a branch through the one holding the node."""
    while node != body:
        parent = node.parent
        if parent.type == "if_statement":
            for name, holds in ARMS:
                if field(parent, name) == node and not entered(node):
                    yield field(parent, "condition"), holds
        place = parent.named_children.index(node)
        for index, guard in enumerate(parent.named_children[:place]):
            if (
                guard.type == "if_statement"
                and not field(guard, "alternative")
                and exits(field(guard, "consequence"))
                and parent.type in ("compound_statement", "case_statement")
                and not any(map(entered, parent.named_children[index + 1 : place + 1]))
            ):
                yield field(guard, "condition"), False
        node = parent


class ValueSets:
    """Values of the byte parameters and locals that hold one definition."""

    def __init__(self, funcs, constants):
        self.funcs = funcs
        self.constants = {name: hex(value) for name, value in constants.items()}
        self.calls = defaultdict(list)
        called = set()
        for fn in funcs.values():
            for call in fn.nodes["call_expression"]:
                callee = field(call, "function")
                self.calls[text(callee)].append((fn, call))
                called.add(callee.start_byte)
        escaped = {
            name
            for fn in funcs.values()
            for name in funcs
            for use in fn.ids[name]
            if use.start_byte not in called and use.parent.type != "function_declarator"
        }
        self.params = {
            (fn.name, name): frozenset()
            for fn in funcs.values()
            if fn.name not in escaped and self.calls[fn.name] and self._private(fn)
            for name in fn.params
            if self.stable(fn, name)
        }
        self._solve()

    @staticmethod
    def _private(fn):
        definition = fn.nodes["function_definition"][0]
        return any(
            part.type == "storage_class_specifier" and text(part) == "static"
            for part in definition.named_children
        )

    def _solve(self):
        """Grow each parameter's set by its arguments until none changes."""
        changed = True
        while changed:
            changed = False
            for (callee, name), old in list(self.params.items()):
                place = self.funcs[callee].params.index(name)
                new = set(old)
                for caller, call in self.calls[callee]:
                    passed = self.values(caller, arguments(call)[place])
                    new.update(EVERY if passed is None else map(BYTE.wrap, passed))
                if len(new) > len(old):
                    self.params[callee, name] = frozenset(new)
                    changed = True

    @staticmethod
    def stable(fn, name):
        """Whether a name is one byte variable that nothing stores into."""
        return fn.unique_byte(name) and not fn.writes[name]

    def _spell(self, node):
        """An expression with its constants as literals, and its other names."""
        names = set()

        def replace(match):
            if match[0] in self.constants:
                return self.constants[match[0]]
            names.add(match[0])
            return match[0]

        code = WORD.sub(replace, " ".join(text(node).split()))
        return code, names - set(ints.FIXED)

    def _defined(self, fn, name):
        if name in fn.params:
            return self.params.get((fn.name, name), EVERY)
        declarator = fn.bindings[name][0].children_by_field_name("declarator")[0]
        value = field(declarator, "value")
        found = self.values(fn, value) if value else None
        return EVERY if found is None else frozenset(map(BYTE.wrap, found))

    def reaching(self, fn, name, node):
        """The values a stable variable can hold where a node stands."""
        allowed = self._defined(fn, name)
        for condition, holds in guards(node, fn.body):
            code, names = self._spell(condition)
            if names == {name}:
                allowed = frozenset(
                    x
                    for x in allowed
                    for got in [evaluate(code, {name: (x, BYTE)})]
                    if got is None or bool(got) == holds
                )
        return allowed

    def values(self, fn, node):
        """Every value an expression of at most one stable variable takes."""
        code, names = self._spell(node)
        if not names:
            found = {evaluate(code, {})}
        elif len(names) == 1 and self.stable(fn, min(names)):
            name = min(names)
            found = {
                evaluate(code, {name: (x, BYTE)}) for x in self.reaching(fn, name, node)
            }
        else:
            return None
        return None if None in found else frozenset(found)

    def exact(self, fn, node):
        """Whether a conversion to a byte changes no value it is given."""
        found = self.values(fn, field(node, "value"))
        return found is not None and found <= EVERY
