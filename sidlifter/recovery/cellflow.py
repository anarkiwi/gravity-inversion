"""Index the stores, consumers and guards of persistent cells in generated C."""

from collections import defaultdict
from dataclasses import dataclass, field as member
from functools import cached_property
import string
from typing import NamedTuple

from c_clearly.legible import opaque

from sidlifter.csyntax import blocks, defines, integer, macros, numbered, numbers
from sidlifter.recovery.global_roles import voice_registers
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.indirect import translation_unit
from sidlifter.recovery.layout_types import pointer
from sidlifter.recovery.record_fields import FILTER, VOICE, copies, sid, unwrap
from sidlifter.recovery.spelling import unnumbered, unprefixed
from sidlifter.recovery.traversal import arguments, field, line, text, walk
from sidlifter.recovery.typed_views import Storage

COMPARE = ("==", "!=", "<", "<=", ">", ">=")
EXITS = ("return_statement", "break_statement", "continue_statement", "goto_statement")
GUARDS = {
    "if_statement": ("consequence", "alternative"),
    "while_statement": ("body",),
    "do_statement": ("body",),
    "for_statement": ("body",),
    "switch_statement": ("body",),
    "conditional_expression": ("consequence", "alternative"),
}
GROUPING = ("parenthesized_expression", "cast_expression")
PREFIXES = ("stored_", "saved_", "voice_", "new_", "read_", "load_")
VERBS = {"accumulate": "modulate", "load": "load", "set": "reset"}
ZERO = ("k", 0, None)


class Use(NamedTuple):
    """One consumer of a value: its class, the part consumed, target and site."""

    kind: str
    how: str
    target: object
    fn: object
    node: object


def group(roles):
    """Name a set of SID registers only when they form one register group."""
    if len(roles) == 1:
        return next(iter(roles))
    for word in ("frequency", "pulse_width", "cutoff"):
        if roles == {word + "_lo", word + "_hi"}:
            return word
    if roles == {"attack_decay", "sustain_release"}:
        return "envelope"
    if roles and roles <= set(VOICE):
        return "voice_registers"
    if roles and roles <= set(FILTER):
        return "filter_registers"
    return None


def array_of(name):
    """The array of a cell spelled as an element, or the cell itself."""
    array, _, index = name.removesuffix("]").partition("[")
    return array if index.replace("_", "a").isalnum() else name


def without(name, *kinds):
    """A name without a last word of one of the kinds, its number aside."""
    rest, _, last = name.rpartition("_")
    return rest if rest and last.rstrip(string.digits) in kinds else name


def named(name):
    """Reduce a cell's spelling to the identifier naming its role."""
    return unprefixed(array_of(name), PREFIXES)


def stem(name):
    """Reduce a recovered name to the structure it describes."""
    name = named(name)
    return name if unnumbered(name).endswith("_to") else unnumbered(name)


def legible(name):
    """Whether an identifier already carries a recovered role."""
    name = array_of(name)
    return not opaque([name]) and not numbered(name, "array", "table")


def addends(value, sign=1):
    """Flatten a sum into its signed terms."""
    if value[0] in ("+", "-"):
        yield from addends(value[1], sign)
        yield from addends(value[2], sign if value[0] == "+" else -sign)
    else:
        yield sign, value


def displacement(value):
    """Sum the constant terms of an index."""
    return sum(sign * term[1] for sign, term in addends(value) if term[0] == "k")


def transition(key, value):
    """Classify one store by how the new value depends on the stored cell."""
    own = ("c", key)
    if value[0] == "k":
        return "set", value[1]
    if value == own:
        return "restore", None
    terms = list(addends(value))
    if (1, own) in terms:
        rest = [(sign, term) for sign, term in terms if term != own]
        if all(term[0] == "k" for _, term in rest):
            return "step", sum(sign * term[1] for sign, term in rest)
        return "accumulate", None
    return ("load", value[1]) if value[0] == "c" else ("compute", None)


def action(changes):
    """Summarize stores as one verb on one machine, resets of others aside."""
    moved = {
        key: {change for change in found if change[0] not in ("set", "restore")}
        for key, found in changes.items()
    }
    stepped = {k for k, found in moved.items() if any(c[0] == "step" for c in found)}
    chosen = stepped or {k for k, found in moved.items() if found} or set(changes)
    names = {stem(key) for key in chosen}
    for kinds in (("lo", "hi"), ("col", "field")):
        if len(names) > 1:
            names = {without(name, *kinds) for name in names}
    if len(names) != 1 or not legible(name := names.pop()):
        return None
    verbs = {
        (
            ("tick" if change[1] < 0 else "advance")
            if change[0] == "step"
            else VERBS.get(change[0], "update")
        )
        for key in chosen
        for change in moved[key] or changes[key]
    }
    return f"{verbs.pop() if len(verbs) == 1 else 'update'}_{name}"


def enclosing(node):
    """The branches and loops whose bodies contain a node."""
    found = set()
    while node.parent:
        if node.parent.type in GUARDS and node != field(node.parent, "condition"):
            found.add(node.parent.start_byte)
        node = node.parent
    return found


def exclusive(first, second):
    """Whether two nodes lie in different arms of one branch."""
    paths = []
    for node in (first, second):
        path = []
        while node.parent:
            path.append(node)
            node = node.parent
        paths.append(path[::-1])
    for a, b in zip(*paths):
        if a != b:
            return a.parent.type == "if_statement" or "case_statement" in (
                a.type,
                b.type,
            )
    return False


class Layout:
    """Constants, tables and accessors declared by a generated header pair."""

    def __init__(self, root, source, header):
        self.symbols = defines(header, source)
        self.values = dict(Storage(header + "\n" + source, ()).values)
        self.inits = {
            name: numbers(self.symbols.get(name + "_INIT", ""))
            for name in blocks(header)
        }
        self.lanes = voice_registers(source)
        self.accessors = {
            name
            for name, macro in macros(header, source).items()
            if macro.params is not None
        }
        self.accessors.update(
            name for name, value in self.symbols.items() if value in self.accessors
        )
        self.tables, self.enumerators = {}, set()
        for node in root.named_children:
            for part in () if node.type == "function_definition" else walk(node):
                self._declare(node, part)

    def _declare(self, node, part):
        value = field(part, "value")
        if part.type == "enumerator" and integer(text(value)) is not None:
            self.values[text(field(part, "name"))] = int(text(value), 0)
            self.enumerators.add(text(field(part, "name")))
        elif part.type == "init_declarator" and "const" in text(node):
            items = value.named_children
            if value.type == "initializer_list" and all(
                n.type == "number_literal" for n in items
            ):
                name = text(field(field(part, "declarator"), "declarator"))
                self.tables[name] = [int(text(n), 0) for n in items]

    @cached_property
    def numbers(self):
        """Every named integer, spelled for the shared register decoder."""
        return {name: str(value) for name, value in self.values.items()}

    def constant(self, name):
        """Whether a table is declared read-only."""
        return name in self.tables or "const " in self.symbols.get(name, "")

    def place(self, name):
        """Resolve a view through aliases and casts to its block and offset."""
        offset, seen = 0, set()
        while name not in seen:
            seen.add(name)
            if name in self.inits:
                return name, offset
            value = self.symbols.get(name, "").strip()
            spec = pointer(value)
            if value.isidentifier():
                name = value
            elif spec and spec.offset is not None:
                name, offset = spec.base, offset + spec.offset
            elif (
                spec
                and {
                    spec.label + "_ORG",
                    spec.base + "_ORG",
                }
                <= self.values.keys()
            ):
                offset += self.values[spec.label + "_ORG"]
                offset -= self.values[spec.base + "_ORG"]
                name = spec.base
        return None


@dataclass
class Facts:
    """Stores, consumers and index terms by cell, and effects by function."""

    stores: dict = member(default_factory=lambda: defaultdict(list))
    evidence: dict = member(default_factory=lambda: defaultdict(list))
    indexes: dict = member(default_factory=lambda: defaultdict(list))
    escaped: set = member(default_factory=set)
    direct: dict = member(default_factory=dict)
    calls: dict = member(default_factory=lambda: defaultdict(list))
    elements: set = member(default_factory=set)


class Unit:
    """Index every store, read and guard of the cells reached from play."""

    def __init__(self, source, header, entry="cgen_play"):
        self.root, self.funcs = translation_unit(source)
        self.layout = Layout(self.root, source, header)
        self.copies = {name: _copies(fn) for name, fn in self.funcs.items()}
        self.facts = Facts()
        fixed, indexed = set(), set()
        for fn in self.funcs.values():
            for call in fn.nodes["call_expression"]:
                target = text(field(call, "function"))
                if target in self.funcs and target not in fn.bindings:
                    self.facts.calls[target].append((fn, call))
            for node in fn.nodes["subscript_expression"]:
                literal = field(node, "index").type == "number_literal"
                (fixed if literal else indexed).add(text(field(node, "argument")))
        self.facts.elements = fixed - indexed
        writes = {fn.name: self._stores(fn) for fn in self.funcs.values()}
        for fn in self.funcs.values():
            self._effects(fn)
            for kind in ("identifier", "call_expression"):
                for node in fn.nodes[kind]:
                    self._read(fn, node, writes[fn.name])
        self.effects = self._closure()
        self.play = self.effects.get(entry, (set(), set()))

    def key(self, fn, node):
        """Spell the persistent cell an lvalue or accessor denotes."""
        node = unwrap(node)
        if node.type == "pointer_expression" and operator(node) == "*":
            node = unwrap(field(node, "argument"))
        name = text(field(node, "argument") or field(node, "function") or node)
        local = name in fn.bindings or not name.isidentifier()
        if node.type == "subscript_expression" and not local:
            index = text(field(node, "index"))
            return f"{name}[{index}]" if name in self.facts.elements else name
        if node.type == "call_expression":
            single = name in self.layout.accessors and len(arguments(node)) == 1
            return name if single else None
        known = name in self.funcs or name in self.layout.values
        return name if node.type == "identifier" and not local and not known else None

    def term(self, fn, node, seen=()):
        """Express a value over cells, constants and unresolved locals."""
        node = unwrap(node)
        name = text(node)
        if node.type == "cast_expression":
            return self.term(fn, field(node, "value"), seen)
        local = node.type == "identifier" and name in fn.bindings
        origin = self.copies[fn.name].get(name) if local else None
        if origin and name not in seen and origin.end_byte <= node.start_byte:
            return self.term(fn, origin, seen + (name,))
        if node.type == "binary_expression":
            sides = (field(node, "left"), field(node, "right"))
            return (operator(node), *(self.term(fn, side, seen) for side in sides))
        if node.type == "number_literal":
            value = ("k", int(name.rstrip("uUlL"), 0), None)
        elif local:
            value = ("l", name)
        elif node.type == "identifier" and name in self.layout.values:
            value = ("k", self.layout.values[name], name)
        else:
            key = self.key(fn, node)
            value = ("c", key) if key else ("?", name)
        return value

    def _feedback(self, fn, key, value):
        """Read a reassigned local as the cell when one of its values loads it."""
        if value[0] == "l":
            origins = [
                field(n, "value")
                for n in fn.nodes["init_declarator"]
                if text(field(n, "declarator")) == value[1]
            ] + [field(n, "right") for n in fn.writes[value[1]] if field(n, "right")]
            if any(self.term(fn, origin) == ("c", key) for origin in origins):
                return ("c", key)
        elif value[0] in ("+", "-"):
            return (value[0], *(self._feedback(fn, key, side) for side in value[1:]))
        return value

    def _stores(self, fn):
        """Record each store's transition and return the written lvalues."""
        writes = set()
        for node in fn.nodes["assignment_expression"] + fn.nodes["update_expression"]:
            target = field(node, "left") or field(node, "argument")
            key = self.key(fn, target)
            if not key:
                continue
            writes.add(unwrap(target).start_byte)
            op = operator(node)
            if node.type == "update_expression":
                value = (op[0], ("c", key), ("k", 1, None))
            else:
                value = self._feedback(fn, key, self.term(fn, field(node, "right")))
                if op != "=":
                    value = (op[:-1], ("c", key), value)
            self.facts.stores[key].append((fn, node, transition(key, value)))
        for node in fn.nodes["subscript_expression"]:
            key = self.key(fn, node)
            if key and field(node, "index").type != "number_literal":
                self.facts.indexes[key].append(self.term(fn, field(node, "index")))
        return writes

    def _effects(self, fn):
        sids = {self.register(fn, call) for call in fn.nodes["call_expression"]}
        stored = {
            key
            for key, sites in self.facts.stores.items()
            if any(site[0] is fn for site in sites)
        }
        callees = {
            name for name, sites in self.facts.calls.items() if _calls(fn, sites)
        }
        self.facts.direct[fn.name] = sids - {None}, stored, callees

    def constants(self, name):
        """Bytes of a constant table, or of a header view play never stores into."""
        layout = self.layout
        if name in layout.tables:
            return layout.tables[name]
        place = layout.place(name)
        size = layout.values.get(name + "_LEN")
        if not place or size is None:
            return None
        for key in self.facts.stores:
            base = array_of(key)
            other = layout.place(base)
            if other is None and base in layout.accessors:
                return None
            if other and other[0] == place[0]:
                end = other[1] + layout.values.get(base + "_LEN", 1 << 16)
                if other[1] < place[1] + size and place[1] < end:
                    return None
        return layout.inits[place[0]][place[1] : place[1] + size]

    def strided(self, fn, node, seen=()):
        """Prove that an added register offset selects a whole voice."""
        value = self.term(fn, node)
        if value[0] == "k":
            return value[1] in (0, 7, 14)
        if value[0] == "c":
            return set(self.constants(value[1]) or (1,)) <= {0, 7, 14}
        token = (fn.name, value[1])
        if value[0] != "l" or value[1] not in fn.params or token in seen:
            return False
        if fn.writes[value[1]] or not self.facts.calls[fn.name]:
            return False
        place = fn.params.index(value[1])
        return all(
            self.strided(caller, arguments(call)[place], seen + (token,))
            for caller, call in self.facts.calls[fn.name]
        )

    def register(self, fn, call):
        """Resolve the SID register of a write whose voice lane is proven."""
        if text(field(call, "function")) != "io_write" or len(arguments(call)) != 2:
            return None
        addr = unwrap(arguments(call)[0])
        base = addr
        if addr.type == "binary_expression" and operator(addr) == "+":
            base = unwrap(field(addr, "left"))
            if base.type != "call_expression" and not self.strided(
                fn, field(addr, "right")
            ):
                return None
        if base.type == "call_expression":
            return self.layout.lanes.get(text(field(base, "function")))
        target = sid(addr, self.layout.numbers)
        return target[0] if target else None

    def _read(self, fn, node, writes):
        """Record how each read of a cell or named constant is consumed."""
        name = text(node)
        if node.type == "identifier":
            parent = node.parent
            if name in self.layout.values and name not in fn.bindings:
                self.facts.evidence[name].extend(self.uses(fn, node))
                return
            if parent.type == "call_expression" and field(parent, "function") == node:
                return
            if field(parent, "argument") == node and parent.type.startswith("subs"):
                node = parent
        key = self.key(fn, node)
        while node.parent.type == "parenthesized_expression" or (
            node.parent.type == "pointer_expression" and operator(node.parent) == "*"
        ):
            node = node.parent
        if node.parent.type == "pointer_expression":
            self.facts.escaped.add(key)
        elif key and node.start_byte not in writes:
            self.facts.evidence[key].extend(self.uses(fn, node))

    def uses(self, fn, node, how="whole", seen=frozenset()):
        """Follow a value to its consumers through copies, calls and returns."""
        parent = node.parent
        while parent.type in GROUPING:
            node, parent = parent, parent.parent
        kind = "guard" if parent.type in GUARDS else parent.type
        if hasattr(self, "_into_" + kind):
            yield from getattr(self, "_into_" + kind)(fn, node, how, seen)

    def _into_binary_expression(self, fn, node, how, seen):
        parent = node.parent
        op = operator(parent)
        left = field(parent, "left") == node
        side = unwrap(field(parent, "right" if left else "left"))
        other = self.term(fn, side)
        if op in COMPARE and text(side) in fn.bindings and legible(text(side)):
            yield Use("relate", how, ("l", text(side)), fn, parent)
        elif op in COMPARE:
            kind = "test" if other[0] == "k" else "relate"
            yield Use(kind, how, other, fn, parent)
        elif op in ("&&", "||"):
            yield Use("test", how, ZERO, fn, parent)
        else:
            part = "sum" if op in ("+", "-") and how in ("whole", "sum") else "bits"
            if op in ("+", "-", "|") and how in ("low", "high"):
                part = how
            elif op in ("+", "|") and other[0] == "<<" and other[2][:2] == ("k", 8):
                part = "low" if how == "whole" else part
            elif op == "<<" and other[:2] == ("k", 8) and how == "whole":
                part = "high"
                yield from self._pair(fn, parent)
            yield from self.uses(fn, parent, part, seen)

    def _into_unary_expression(self, fn, node, _, seen):
        yield from self.uses(fn, node.parent, "bits", seen)

    def _into_subscript_expression(self, fn, node, how, _):
        parent = node.parent
        if field(parent, "index") == node and (key := self.key(fn, parent)):
            yield Use("index", how, key, fn, parent)

    def _into_init_declarator(self, fn, node, how, seen):
        name = text(field(node.parent, "declarator"))
        for use in fn.ids[name] if name in self.copies[fn.name] else ():
            if use.start_byte > node.parent.end_byte:
                yield from self.uses(fn, use, how, seen)

    def _into_assignment_expression(self, fn, node, how, seen):
        parent = node.parent
        if field(parent, "right") != node:
            return
        part = how if operator(parent) == "=" else "sum"
        token = (parent.start_byte, part)
        if key := self.key(fn, field(parent, "left")):
            yield Use("store", part, key, fn, parent)
        elif token not in seen:
            for use in self.reached(fn, parent):
                yield from self.uses(fn, use, part, seen | {token})

    def _into_argument_list(self, fn, node, how, seen):
        call = node.parent.parent
        if call.type != "call_expression":
            return
        name = text(field(call, "function"))
        place = arguments(call).index(node)
        target = self.funcs.get(name)
        if name == "io_write" and name not in fn.bindings:
            if place == 0:
                yield Use("address", how, None, fn, call)
            elif role := self.register(fn, call):
                yield Use("sid", how, role, fn, call)
        elif name in self.layout.accessors:
            if len(arguments(call)) == 1 and legible(name):
                yield Use("index", how, name, fn, call)
        elif target and place < len(target.params):
            param = target.params[place]
            token = (name, param)
            if token in seen or target.writes[param] or not target.unique_byte(param):
                return
            for use in target.ids[param][1:]:
                yield from self.uses(target, use, how, seen | {token})

    def _into_guard(self, fn, node, how, _):
        if field(node.parent, "condition") in (node, node.parent):
            yield Use("test", how, ZERO, fn, node.parent)

    def _into_return_statement(self, fn, _, how, seen):
        token = ("return", fn.name)
        for caller, call in () if token in seen else self.facts.calls[fn.name]:
            yield from self.uses(caller, call, how, seen | {token})

    def reached(self, fn, store):
        """Yield later reads of a reassigned local that its store may reach."""
        name = text(field(store, "left"))
        if not fn.unique_byte(name):
            return
        outer = enclosing(store)
        later = [
            n.start_byte
            for n in fn.writes[name]
            if n.start_byte > store.end_byte
            and not exclusive(store, n)
            and enclosing(n) <= outer
        ]
        stop = min(later, default=fn.body.end_byte)
        for use in fn.ids[name]:
            if store.end_byte < use.start_byte < stop and not exclusive(store, use):
                yield use

    def _pair(self, fn, node):
        """Find the low byte joined with a value shifted into the high byte."""
        while node.parent.type in GROUPING:
            node = node.parent
        word = node.parent
        if word.type == "binary_expression" and operator(word) in ("|", "+"):
            side = "right" if field(word, "left") == node else "left"
            low = self.term(fn, field(word, side))
            if low[0] == "c":
                yield Use("pair", "whole", low[1], fn, word)

    def _closure(self):
        """Close each function's SID writes and cell stores over its callees."""
        effects = {
            name: (set(sids), set(stored))
            for name, (sids, stored, _) in self.facts.direct.items()
        }
        changed = True
        while changed:
            changed = False
            for name, (_, _, callees) in self.facts.direct.items():
                for callee in callees:
                    for mine, theirs in zip(effects[name], effects[callee]):
                        changed |= not theirs <= mine
                        mine |= theirs
        return effects

    def within(self, fn, spans, apart=None):
        """Collect the SID writes, cell stores and calls of source ranges."""

        def inside(node):
            return spans is None or any(a <= node.start_byte < b for a, b in spans)

        changes = defaultdict(set)
        for key, sites in self.facts.stores.items():
            for owner, node, change in sites:
                if owner is fn and inside(node) and key != apart:
                    changes[key].add(change)
        calls = [c for c in fn.nodes["call_expression"] if inside(c)]
        writes = [c for c in calls if text(field(c, "function")) == "io_write"]
        called = [
            self.funcs[name]
            for name in (text(field(c, "function")) for c in calls)
            if name in self.funcs and name not in fn.bindings
        ]
        flows = [
            use
            for node in fn.nodes["assignment_expression"]
            if inside(node) and text(field(node, "left")) in fn.bindings
            for read in self.reached(fn, node)
            for use in self.uses(fn, read)
        ]
        return changes, [self.register(fn, c) for c in writes], called, flows

    def gated(self, fn, node):
        """Collect what a guard decides: its arms and the code an exit skips."""
        while node.type not in GUARDS:
            node = node.parent
            if node is None or node.type == "function_definition":
                return set(), set()
        arms = [arm for name in GUARDS[node.type] if (arm := field(node, name))]
        spans = [(arm.start_byte, arm.end_byte) for arm in arms]
        if node.type == "if_statement" and any(
            n.type in EXITS for arm in arms for n in walk(arm)
        ):
            spans.append((node.end_byte, node.parent.end_byte))
        changes, writes, called, flows = self.within(fn, spans)
        sids = set(writes) - {None}
        stored = set(changes)
        for callee in called:
            sids |= self.effects[callee.name][0]
            stored |= self.effects[callee.name][1]
        sids |= {use.target for use in flows if use.kind == "sid"}
        stored |= {use.target for use in flows if use.kind == "store"}
        return sids, stored

    def summary(self, sids, stored, key=None):
        """Name the single machine or register group a set of effects drives."""
        if sids:
            if len(self.play[0]) > 1 and sids >= self.play[0]:
                return "play"
            return group(sids)
        names = {stem(k) for k in stored if k != key}
        if len(names) == 1 and legible(name := names.pop()):
            return name
        return None

    def action(self, fn, spans=None, apart=None):
        """Name the machine transition a function or one of its regions performs.

        Stores to the cell ``apart`` are bookkeeping of the caller's question.
        """
        changes, writes, called, _ = self.within(fn, spans, apart)
        calls = [text(field(c, "function")) for c in fn.nodes["call_expression"]]
        if calls == ["trap"] and spans is None and len(fn.body.named_children) == 1:
            code = text(arguments(fn.nodes["call_expression"][0])[0])
            return "trap_" + code.lower() if code.isalnum() else None
        if writes:
            role = group(set(writes)) if all(writes) else None
            return "write_" + role if role else None
        if spans is None and not any(self.effects[fn.name]):
            return self._result(fn)
        if not changes and len(called) == 1 and called[0] is not fn:
            return self.action(called[0])
        return action(changes)

    def lines(self, fn):
        """Source lines of a function's own stores and device writes."""
        sites = [
            s[1] for found in self.facts.stores.values() for s in found if s[0] is fn
        ]
        sites += [c for c in fn.nodes["call_expression"] if self.register(fn, c)]
        return sorted({line(node) for node in sites} or {line(fn.body)})

    def _result(self, fn):
        """Name a function without effects by the one role its result takes."""
        roles = set()
        for caller, call in self.facts.calls[fn.name]:
            for use in self.uses(caller, call):
                if use.kind == "sid" and use.how != "sum":
                    roles.add(use.target + ("_bits" if use.how == "bits" else ""))
                elif use.kind == "store" and use.how == "whole":
                    roles.add(named(use.target))
        role = roles.pop() if len(roles) == 1 else ""
        return "compute_" + role if role and legible(role) else None


def _calls(fn, sites):
    return any(caller is fn for caller, _ in sites)


def _copies(fn):
    """Initialized byte and word locals that are never reassigned."""
    found = copies(fn)
    for node in fn.nodes["init_declarator"]:
        name = text(field(node, "declarator"))
        if fn.unique_scalar(name, "uint16_t") and not fn.writes[name]:
            found[name] = field(node, "value")
    return found
