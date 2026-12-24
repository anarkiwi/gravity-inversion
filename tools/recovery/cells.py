"""Classify persistent cells as machines by their transitions and consumers."""

from collections import Counter, defaultdict
import re

from wayward_eagle.legible import opaque

from recovery.index_flow import operator
from recovery.indirect import translation_unit
from recovery.layout_rewrite import extend_header, format_changes, unique
from recovery.layout_types import DEFINE, pointer
from recovery.record_fields import FILTER, VOICE, copies, sid, unwrap
from recovery.share_records import splice
from recovery.traversal import arguments, field, line, text, walk
from recovery.typed_views import Storage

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
LANE = re.compile(r"^#define (SID_V_\w+)\(k\)\s+\((0xD40[0-6]) \+ 7 \* \(k\)\)", re.M)
ACCESSOR = re.compile(r"^#[ \t]*define[ \t]+(\w+)\(", re.M)
PREFIX = re.compile(r"^(?:stored|saved|voice|new|read|load)_")
INIT = re.compile(r"^#define (\w+)_INIT[ \t]*((?:\\\n|[^\n])*)", re.M)
GENERIC = re.compile(r"(?:array|table)\d+")
VERBS = {"accumulate": "modulate", "load": "load", "set": "reset"}


def group(roles):
    """Name a set of SID registers only when they form one register group."""
    if len(roles) == 1:
        return next(iter(roles))
    for stem in ("frequency", "pulse_width", "cutoff"):
        if roles == {stem + "_lo", stem + "_hi"}:
            return stem
    if roles == {"attack_decay", "sustain_release"}:
        return "envelope"
    if roles and roles <= set(VOICE):
        return "voice_registers"
    if roles and roles <= set(FILTER):
        return "filter_registers"
    return None


def named(name):
    """Reduce a cell's spelling to the identifier naming its role."""
    return PREFIX.sub("", re.sub(r"\[\w+\]$", "", name))


def stem(name):
    """Reduce a recovered name to the structure it describes."""
    return re.sub(r"(?<!_to)_\d+$", "", named(name))


def legible(name):
    """Whether an identifier already carries a recovered role."""
    name = re.sub(r"\[\w+\]$", "", name)
    return not opaque([name]) and not GENERIC.fullmatch(name)


def addends(value, sign=1):
    """Flatten a sum into its signed terms."""
    if value[0] in ("+", "-"):
        yield from addends(value[1], sign)
        yield from addends(value[2], sign if value[0] == "+" else -sign)
    else:
        yield sign, value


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
    if value[0] == "c":
        return "load", value[1]
    return "compute", None


class Unit:
    """Index every store, read and guard of the cells reached from play."""

    def __init__(self, source, header, entry="cgen_play"):
        self.root, self.funcs = translation_unit(source)
        self.symbols = dict(DEFINE.findall(header + "\n" + source))
        blocks = set(re.findall(r"\buint8_t\s+(\w+)\[\1_LEN\]", header))
        self.values = dict(Storage(header + "\n" + source, ()).values)
        self.inits = {
            name: [int(v, 0) for v in re.findall(r"0[xX][\da-fA-F]+|\d+", body)]
            for name, body in INIT.findall(header)
            if name in blocks
        }
        self.numbers = {name: str(value) for name, value in self.values.items()}
        self.tables = {}
        self.enumerators = set()
        self.lanes = {
            name: VOICE[int(value, 0) - 0xD400] for name, value in LANE.findall(source)
        }
        self.accessors = set(ACCESSOR.findall(header + "\n" + source))
        for name, value in self.symbols.items():
            if value.strip() in self.accessors:
                self.accessors.add(name)
        self._constants()
        self.copies = {name: _copies(fn) for name, fn in self.funcs.items()}
        self.calls = defaultdict(list)
        self.elements = self._elements()
        for fn in self.funcs.values():
            for call in fn.nodes["call_expression"]:
                target = text(field(call, "function"))
                if target in self.funcs and target not in fn.bindings:
                    self.calls[target].append((fn, call))
        self.stores = defaultdict(list)
        self.escaped = set()
        self.indexes = defaultdict(list)
        self.evidence = defaultdict(list)
        self.direct = {}
        for fn in self.funcs.values():
            self._collect(fn)
        self.effects = self._closure()
        self.play = self.effects.get(entry, (set(), set()))

    def _constants(self):
        for node in self.root.named_children:
            for part in () if node.type == "function_definition" else walk(node):
                if part.type == "enumerator" and field(part, "value"):
                    value = text(field(part, "value"))
                    if re.fullmatch(r"0[xX][\da-fA-F]+|\d+", value):
                        self.values[text(field(part, "name"))] = int(value, 0)
                        self.enumerators.add(text(field(part, "name")))
                elif part.type == "init_declarator" and "const" in text(node):
                    items = field(part, "value")
                    if items.type == "initializer_list" and all(
                        n.type == "number_literal" for n in items.named_children
                    ):
                        name = text(field(field(part, "declarator"), "declarator"))
                        self.tables[name] = [
                            int(text(n), 0) for n in items.named_children
                        ]

    def _elements(self):
        """Arrays only ever subscripted by literals hold one cell per element."""
        fixed, indexed = set(), set()
        for fn in self.funcs.values():
            for node in fn.nodes["subscript_expression"]:
                name = text(field(node, "argument"))
                literal = field(node, "index").type == "number_literal"
                (fixed if literal else indexed).add(name)
        return fixed - indexed

    def key(self, fn, node):
        """Spell the persistent cell an lvalue or accessor denotes."""
        node = unwrap(node)
        if node.type == "pointer_expression" and operator(node) == "*":
            node = unwrap(field(node, "argument"))
        name = text(node)
        if node.type == "subscript_expression":
            name = text(field(node, "argument"))
            if not name.isidentifier() or name in fn.bindings:
                return None
            if name in self.elements:
                return f"{name}[{text(field(node, 'index'))}]"
            return name
        if node.type == "call_expression":
            name = text(field(node, "function"))
            return name if name in self.accessors else None
        if node.type != "identifier" or name in fn.bindings or name in self.funcs:
            return None
        return None if name in self.values else name

    def term(self, fn, node, seen=()):
        """Express a value over cells, constants and unresolved locals."""
        node = unwrap(node)
        name = text(node)
        if node.type == "number_literal":
            return ("k", int(name.rstrip("uUlL"), 0), None)
        if node.type == "cast_expression":
            return self.term(fn, field(node, "value"), seen)
        if node.type == "identifier" and name in fn.bindings:
            origin = self.copies[fn.name].get(name)
            if origin and name not in seen and origin.end_byte <= node.start_byte:
                return self.term(fn, origin, seen + (name,))
            return ("l", name)
        if node.type == "identifier" and name in self.values:
            return ("k", self.values[name], name)
        if key := self.key(fn, node):
            return ("c", key)
        if node.type == "binary_expression":
            return (
                operator(node),
                self.term(fn, field(node, "left"), seen),
                self.term(fn, field(node, "right"), seen),
            )
        return ("?", name)

    def _feedback(self, fn, key, value):
        """Read a reassigned local as the cell when one of its values loads it."""
        if value[0] == "l":
            name = value[1]
            origins = [
                field(n, "value")
                for n in fn.nodes["init_declarator"]
                if text(field(n, "declarator")) == name
            ] + [field(n, "right") for n in fn.writes[name] if field(n, "right")]
            if any(self.term(fn, origin) == ("c", key) for origin in origins):
                return ("c", key)
        elif value[0] in ("+", "-"):
            return (value[0], *(self._feedback(fn, key, side) for side in value[1:]))
        return value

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
            elif spec and spec[1] is not None:
                name, offset = spec[0], offset + int(spec[1], 0)
            elif spec and {spec[2] + "_ORG", spec[0] + "_ORG"} <= self.values.keys():
                offset += self.values[spec[2] + "_ORG"] - self.values[spec[0] + "_ORG"]
                name = spec[0]
        return None

    def constants(self, name):
        """Bytes of a constant table, or of a header view play never stores into."""
        if name in self.tables:
            return self.tables[name]
        place = self.place(name)
        size = self.values.get(name + "_LEN")
        if not place or size is None or place[0] not in self.inits:
            return None
        for key in self.stores:
            base = re.sub(r"\[\w+\]$", "", key)
            other = self.place(base)
            if other is None and base in self.accessors:
                return None
            if other and other[0] == place[0]:
                end = other[1] + self.values.get(base + "_LEN", 1 << 16)
                if other[1] < place[1] + size and place[1] < end:
                    return None
        return self.inits[place[0]][place[1] : place[1] + size]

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
        if fn.writes[value[1]] or not self.calls[fn.name]:
            return False
        place = fn.params.index(value[1])
        return all(
            self.strided(caller, arguments(call)[place], seen + (token,))
            for caller, call in self.calls[fn.name]
        )

    def register(self, fn, call):
        """Resolve the SID register of a write whose voice lane is proven."""
        if text(field(call, "function")) != "io_write" or len(arguments(call)) != 2:
            return None
        addr = unwrap(arguments(call)[0])
        if addr.type == "binary_expression" and operator(addr) == "+":
            base = unwrap(field(addr, "left"))
            if base.type == "call_expression":
                return self.lanes.get(text(field(base, "function")))
            if not self.strided(fn, field(addr, "right")):
                return None
        elif addr.type == "call_expression":
            return self.lanes.get(text(field(addr, "function")))
        target = sid(addr, self.numbers)
        return target[0] if target else None

    def _collect(self, fn):
        sids, stored, callees = set(), set(), set()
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
            self.stores[key].append((fn, node, transition(key, value)))
            stored.add(key)
        for call in fn.nodes["call_expression"]:
            name = text(field(call, "function"))
            if role := self.register(fn, call):
                sids.add(role)
            elif name in self.funcs and name not in fn.bindings:
                callees.add(name)
        self.direct[fn.name] = sids, stored, callees
        for kind in ("identifier", "call_expression"):
            for node in fn.nodes[kind]:
                self._read(fn, node, writes)
        for node in fn.nodes["subscript_expression"]:
            key = self.key(fn, node)
            if key and field(node, "index").type != "number_literal":
                self.indexes[key].append(self.term(fn, field(node, "index")))

    def bases(self, key):
        """Collect the constant displacements a table is subscripted at."""
        return {
            sum(sign * term[1] for sign, term in addends(value) if term[0] == "k")
            for value in self.indexes[key]
        }

    def _read(self, fn, node, writes):
        """Record how each read of a cell or named constant is consumed."""
        name = text(node)
        if node.type == "identifier":
            parent = node.parent
            if name in self.values and name not in fn.bindings:
                self.evidence[name].extend(self.uses(fn, node))
                return
            if (
                parent.type == "subscript_expression"
                and field(parent, "argument") == node
            ):
                node = parent
            elif parent.type == "call_expression" and field(parent, "function") == node:
                return
        key = self.key(fn, node)
        while node.parent.type == "parenthesized_expression" or (
            node.parent.type == "pointer_expression" and operator(node.parent) == "*"
        ):
            node = node.parent
        if node.parent.type == "pointer_expression":
            self.escaped.add(key)
        elif key and node.start_byte not in writes:
            self.evidence[key].extend(self.uses(fn, node))

    def uses(self, fn, node, how="whole", seen=frozenset()):
        """Follow a value to its consumers through copies, calls and returns."""
        parent = node.parent
        while parent.type in ("parenthesized_expression", "cast_expression"):
            node, parent = parent, parent.parent
        kind = parent.type
        if kind == "binary_expression":
            op = operator(parent)
            left = field(parent, "left") == node
            other = self.term(fn, field(parent, "right" if left else "left"))
            if op in COMPARE:
                yield ("test" if other[0] == "k" else "relate", how, other), fn, parent
            elif op in ("&&", "||"):
                yield ("test", how, ("k", 0, None)), fn, parent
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
        elif kind == "unary_expression":
            yield from self.uses(fn, parent, "bits", seen)
        elif kind == "subscript_expression" and field(parent, "index") == node:
            if key := self.key(fn, parent):
                yield ("index", how, key), fn, parent
        elif kind == "init_declarator":
            name = text(field(parent, "declarator"))
            if name in self.copies[fn.name]:
                for use in fn.ids[name]:
                    if use.start_byte > parent.end_byte:
                        yield from self.uses(fn, use, how, seen)
        elif kind == "assignment_expression" and field(parent, "right") == node:
            key = self.key(fn, field(parent, "left"))
            part = how if operator(parent) == "=" else "sum"
            if key:
                yield ("store", part, key), fn, parent
            elif (parent.start_byte, part) not in seen:
                for use in self.reached(fn, parent):
                    yield from self.uses(
                        fn, use, part, seen | {(parent.start_byte, part)}
                    )
        elif kind == "argument_list":
            yield from self._argument(fn, node, parent.parent, how, seen)
        elif kind in GUARDS and field(parent, "condition") in (node, node.parent):
            yield ("test", how, ("k", 0, None)), fn, parent
        elif kind == "return_statement" and ("return", fn.name) not in seen:
            for caller, call in self.calls[fn.name]:
                yield from self.uses(caller, call, how, seen | {("return", fn.name)})

    def reached(self, fn, store):
        """Yield later reads of a reassigned local that its store may reach."""
        name = text(field(store, "left"))
        if not fn.unique_byte(name):
            return
        outer = _enclosing(store)
        later = [
            n.start_byte
            for n in fn.writes[name]
            if n.start_byte > store.end_byte
            and not _exclusive(store, n)
            and _enclosing(n) <= outer
        ]
        stop = min(later, default=fn.body.end_byte)
        for use in fn.ids[name]:
            if store.end_byte < use.start_byte < stop and not _exclusive(store, use):
                yield use

    def _pair(self, fn, node):
        """Find the low byte joined with a value shifted into the high byte."""
        while node.parent.type in ("parenthesized_expression", "cast_expression"):
            node = node.parent
        word = node.parent
        if word.type == "binary_expression" and operator(word) in ("|", "+"):
            side = "right" if field(word, "left") == node else "left"
            low = self.term(fn, field(word, side))
            if low[0] == "c":
                yield ("pair", "whole", low[1]), fn, word

    def _argument(self, fn, node, call, how, seen):
        if call.type != "call_expression":
            return
        name = text(field(call, "function"))
        place = arguments(call).index(node)
        target = self.funcs.get(name)
        if name == "io_write" and name not in fn.bindings:
            if place == 0:
                yield ("address", how, None), fn, call
            elif role := self.register(fn, call):
                yield ("sid", how, role), fn, call
        elif name in self.accessors:
            yield ("index", how, name), fn, call
        elif target and place < len(target.params):
            param = target.params[place]
            token = (name, param)
            if token in seen or target.writes[param] or not target.unique_byte(param):
                return
            for use in target.ids[param][1:]:
                yield from self.uses(target, use, how, seen | {token})

    def _closure(self):
        """Close each function's SID writes and cell stores over its callees."""
        effects = {
            name: (set(sids), set(stored))
            for name, (sids, stored, _) in self.direct.items()
        }
        changed = True
        while changed:
            changed = False
            for name, (_, _, callees) in self.direct.items():
                for callee in callees:
                    for mine, theirs in zip(effects[name], effects[callee]):
                        if not theirs <= mine:
                            mine |= theirs
                            changed = True
        return effects

    def within(self, fn, spans):
        """Collect the SID writes and cell stores of source ranges."""
        sids, stored = set(), set()

        def inside(node):
            return any(a <= node.start_byte < b for a, b in spans)

        for key, sites in self.stores.items():
            if any(site[0] is fn and inside(site[1]) for site in sites):
                stored.add(key)
        for node in fn.nodes["assignment_expression"]:
            if inside(node) and text(field(node, "left")) in fn.bindings:
                for use in self.reached(fn, node):
                    for item, _, _ in self.uses(fn, use):
                        if item[0] in ("store", "sid"):
                            (stored if item[0] == "store" else sids).add(item[2])
        for call in fn.nodes["call_expression"]:
            if not inside(call):
                continue
            name = text(field(call, "function"))
            if role := self.register(fn, call):
                sids.add(role)
            elif name in self.effects and name not in fn.bindings:
                sids |= self.effects[name][0]
                stored |= self.effects[name][1]
        return sids, stored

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
        return self.within(fn, spans)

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

        def inside(node):
            return spans is None or any(a <= node.start_byte < b for a, b in spans)

        calls = [c for c in fn.nodes["call_expression"] if inside(c)]
        names = [text(field(c, "function")) for c in calls]
        if names == ["trap"] and spans is None and len(fn.body.named_children) == 1:
            code = text(arguments(calls[0])[0])
            return "trap_" + code.lower() if code.isalnum() else None
        writes = [self.register(fn, c) for c, n in zip(calls, names) if n == "io_write"]
        if writes:
            role = group(set(writes)) if all(writes) else None
            return "write_" + role if role else None
        if spans is None and not any(self.effects[fn.name]):
            return self._result(fn)
        changes = defaultdict(set)
        for key, sites in self.stores.items():
            for owner, node, change in sites:
                if owner is fn and inside(node) and key != apart:
                    changes[key].add(change)
        called = [self.funcs[n] for n in names if n in self.funcs]
        if not changes and len(called) == 1 and called[0] is not fn:
            return self.action(called[0])
        return _transition(changes)

    def lines(self, fn):
        """Source lines of a function's own stores and device writes."""
        sites = [s[1] for found in self.stores.values() for s in found if s[0] is fn]
        sites += [c for c in fn.nodes["call_expression"] if self.register(fn, c)]
        return sorted({line(node) for node in sites} or {line(fn.body)})

    def _result(self, fn):
        """Name a function without effects by the one role its result takes."""
        roles = set()
        for caller, call in self.calls[fn.name]:
            for item, _, _ in self.uses(caller, call):
                if item[0] == "sid" and item[1] != "sum":
                    roles.add(item[2] + ("_bits" if item[1] == "bits" else ""))
                elif item[0] == "store" and item[1] == "whole":
                    roles.add(named(item[2]))
        role = roles.pop() if len(roles) == 1 else ""
        return "compute_" + role if role and legible(role) else None


def _transition(changes):
    """Summarize stores as one verb on one machine, resets of others aside."""
    moved = {
        key: {change for change in found if change[0] not in ("set", "restore")}
        for key, found in changes.items()
    }
    stepped = {k for k, found in moved.items() if any(c[0] == "step" for c in found)}
    chosen = stepped or {k for k, found in moved.items() if found} or set(changes)
    names = {stem(key) for key in chosen}
    for part in (r"_(?:lo|hi)$", r"_(?:col|field)\d+$"):
        if len(names) > 1:
            names = {re.sub(part, "", name) for name in names}
    if len(names) != 1 or not legible(name := names.pop()):
        return None
    found = set().union(*(moved[key] or changes[key] for key in chosen))
    verbs = {
        (
            ("tick" if change[1] < 0 else "advance")
            if change[0] == "step"
            else VERBS.get(change[0], "update")
        )
        for change in found
    }
    return f"{verbs.pop() if len(verbs) == 1 else 'update'}_{name}"


class Roles:
    """Select one proven role per anonymous cell from its transitions and uses."""

    def __init__(self, unit):
        self.unit = unit

    def _names(self, items, part=None):
        """Split the cells an evidence class refers to by whether they are named."""
        found = {
            item[2]
            for item, _, _ in items
            if isinstance(item[2], str) and (part is None or item[1] in part)
        }
        names = {named(k) for k in found if legible(k)}
        return names, any(not legible(k) for k in found)

    def kind(self, key):
        """Separate named constants and indexed read-only tables from state."""
        if key in self.unit.values:
            return "constant"
        constant = key in self.unit.tables or "const " in self.unit.symbols.get(key, "")
        return "table" if constant and self.unit.indexes.get(key) else "cell"

    def machine(self, key):
        """Summarize the transition kinds, strides and values of one cell."""
        kinds = Counter(site[2][0] for site in self.unit.stores.get(key, ()))
        strides = {s[2][1] for s in self.unit.stores.get(key, ()) if s[2][0] == "step"}
        values = {s[2][1] for s in self.unit.stores.get(key, ()) if s[2][0] == "set"}
        tests = [e for e in self.unit.evidence[key] if e[0][0] == "test"]
        values |= {e[0][2][1] for e in tests if e[0][1] == "whole" and e[0][2][1]}
        if strides:
            role = "countdown" if max(strides) < 0 else "counter"
        elif "accumulate" in kinds:
            role = "accumulator"
        elif kinds and set(kinds) <= {"set", "restore"}:
            role = "mode"
        else:
            role = "latch" if kinds else self.kind(key)
        return role, kinds, sorted(values)

    def operand(self, key):
        """Locate a table read through one named cursor word at a fixed offset."""
        origin = self.unit.values.get(key + "_ORG")
        found = set()
        for value in self.unit.indexes[key]:
            terms = list(addends(value))
            words = {_word(term) for _, term in terms if term[0] != "k"}
            offset = sum(sign * term[1] for sign, term in terms if term[0] == "k")
            found.add((words.pop() if len(words) == 1 else None, offset))
        if origin is None or len(found) != 1 or not next(iter(found))[0]:
            return None
        cursor, offset = found.pop()
        return cursor, (offset + origin) & 0xFFFF

    def candidates(self, key):
        """Yield ``(name, pending)`` per evidence class, strongest first."""
        unit = self.unit
        role, kinds, _ = self.machine(key)
        kind = self.kind(key)
        by = defaultdict(list)
        for item in unit.evidence[key]:
            by[item[0][0]].append(item)

        operand = self.operand(key) if kind == "table" else None

        def one(names, cell, constant=None, table=None):
            if operand and table:
                table = operand[0] + "_" + table.removesuffix("_table")
            suffix = {"cell": cell, "constant": constant, "table": table}[kind]
            if len(names) != 1 or suffix is None:
                return None
            name = next(iter(names))
            own = operand and re.fullmatch(operand[0] + r"_(?:base|addr)_(lo|hi)", name)
            return suffix.replace("@", "redirect_" + own[1] if own else name)

        if kind == "constant" and by["address"]:
            yield _register(unit.values[key]), False
            return
        sinks = {item[2] for item, _, _ in by["sid"] if item[1] != "sum"}
        if all(item[1] == "bits" for item, _, _ in by["sid"]):
            sinks = {name + "_bits" for name in sinks}
        ticking = role in ("accumulator", "countdown", "counter")
        yield one(
            sinks, f"@_{role}" if ticking else "stored_@", "@_value", "@_table"
        ), False
        loads = {s[2][1] for s in unit.stores.get(key, ()) if s[2][0] == "load"}
        if loads and set(kinds) <= {"load", "set", "restore"}:
            names = {named(k) for k in loads if legible(k)}
            yield one(names, "stored_@"), any(not legible(k) for k in loads)
        names, pending = self._names(by["pair"])
        names = {name[:-2] + "hi" for name in names if name.endswith("_lo")}
        yield one(names, "stored_@"), pending
        for half, suffix in (("low", "@_base_lo"), ("high", "@_base_hi")):
            if by["index"] and all(item[1] == half for item, _, _ in by["index"]):
                names, pending = self._names(by["index"])
                names = {re.sub(r"_(?:field|col)\d+(_\d+)?$", "", n) for n in names}
                yield one(names, suffix), pending
        names, pending = self._names(by["store"], ("whole",))
        names = {re.sub(r"_source(_\d+)?$", "", name) for name in names}
        if any(re.search(r"count(?:down|er)", name) for name in names):
            yield one(names, "@_source", "@_reload", "@_table"), pending
        else:
            yield one(names, "stored_@", "@_preset", "@_table"), pending
        names, pending = self._names(by["index"], ("whole", "sum"))
        base = all(item[1] == "sum" for item, _, _ in by["index"])
        moving = role in ("countdown", "counter")
        yield one(
            names, "@_pos" if moving else "@_index", "@_base" if base else "@_index"
        ), pending
        names, pending = self._names(by["store"], ("sum",))
        feedback = any(
            site[1] == node and site[2][0] in ("step", "accumulate")
            for item, _, node in by["store"]
            for site in unit.stores.get(item[2], ())
        )
        suffix = "@_step" if feedback else "@_offset"
        yield one(names, suffix, suffix, suffix + "_table"), pending
        related = [
            (("relate", how, other[1]), fn, node)
            for (_, how, other), fn, node in by["relate"]
            if other[0] == "c"
        ]
        names, pending = self._names(related, ("whole",))
        yield one(names, "@_limit", "@_limit", "@_limit_table"), pending
        gates = [unit.gated(fn, node) for _, fn, node in by["test"]]
        if gates and kind != "table":
            sids = set().union(*(g[0] for g in gates))
            stored = set().union(*(g[1] for g in gates))
            pending = any(not legible(k) for k in stored if k != key)
            gate = unit.summary(sids, stored, key)
            suffix = role if role in ("mode", "countdown", "counter") else "flag"
            yield one({gate} - {None}, "@_" + suffix, "@_enable"), pending and not sids
        if role in ("countdown", "counter") and by["test"]:
            yield role, False
        if operand:
            yield f"{operand[0]}_operand{operand[1]}", False

    def states(self, key):
        """Name the literals a mode is compared with by what each arm performs.

        Returns ``{value: (action, literal nodes)}`` over guards and stores.
        """
        unit = self.unit
        actions, sites = defaultdict(set), defaultdict(list)
        for (kind, how, other), fn, node in unit.evidence[key]:
            if kind != "test" or how != "whole" or node.type != "binary_expression":
                continue
            literal = next(
                (n for n in node.named_children if n.type == "number_literal"), None
            )
            guard = node.parent.parent
            if operator(node) not in ("==", "!=") or literal is None:
                continue
            arm = guard.type == "if_statement" and field(
                guard, "consequence" if operator(node) == "==" else "alternative"
            )
            span = [(arm.start_byte, arm.end_byte)] if arm else []
            actions[other[1]].add(unit.action(fn, span, key) if span else None)
            sites[other[1]].append(literal)
        for _, node, change in unit.stores.get(key, ()):
            value = field(node, "right")
            if change[0] == "set" and value and value.type == "number_literal":
                sites[change[1]].append(value)
        return {
            value: (min(found), sites[value])
            for value, found in actions.items()
            if len(found) == 1 and None not in found
        }

    def select(self, final=False):
        """Name each anonymous cell whose strongest evidence is resolved.

        A final round breaks mutual dependence by naming state before tables.
        """
        names = {}
        for key in sorted(set(self.unit.evidence) | set(self.unit.stores)):
            if legible(key) or len(self.unit.bases(key)) > 1:
                continue
            for name, pending in self.candidates(key):
                if name and legible(name):
                    names[key] = name
                if name or (pending and not final):
                    break
        state = {k: v for k, v in names.items() if self.kind(k) != "table"}
        return state if final and state else names


def _word(value):
    """Name the cursor whose low and high bytes form an address."""
    if value[0] == "c" and value[1].startswith("load_"):
        name = value[1]
    elif value[0] in ("|", "+") and len(value) == 3:
        high, low = sorted(value[1:], key=lambda side: side[0] == "c")
        if high[0] != "<<" or high[2][:2] != ("k", 8) or low[0] != "c":
            return None
        name = low[1]
        if high[1] != ("c", name[:-2] + "hi") or not name.endswith("_lo"):
            return None
    else:
        return None
    name = re.sub(r"(?:_(?:lo|base|addr))+$", "", stem(name))
    return name if legible(name) else None


def _enclosing(node):
    """The branches and loops whose bodies contain a node."""
    found = set()
    while node.parent:
        if node.parent.type in GUARDS and node != field(node.parent, "condition"):
            found.add(node.parent.start_byte)
        node = node.parent
    return found


def _exclusive(first, second):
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


def _copies(fn):
    """Initialized byte and word locals that are never reassigned."""
    found = copies(fn)
    for node in fn.nodes["init_declarator"]:
        name = text(field(node, "declarator"))
        if fn.unique_scalar(name, "uint16_t") and not fn.writes[name]:
            found[name] = field(node, "value")
    return found


def _register(address):
    """Spell the SID register at a literal address."""
    offset = address - 0xD400
    if 0 <= offset < 21:
        return f"SID_V{offset // 7 + 1}_{VOICE[offset % 7].upper()}"
    return "SID_" + FILTER[offset - 21].upper() if 21 <= offset <= 24 else None


def _carries(fn):
    """Name comparison results by the sign with which sums consume them."""
    names = {}
    for name, decls in fn.bindings.items():
        if not opaque([name]) or re.fullmatch(r"v\d+", name) or len(decls) != 1:
            continue
        values = [
            unwrap(field(n.parent, "value") or field(n.parent, "right") or n)
            for n in fn.ids[name]
            if n.parent.type in ("init_declarator", "assignment_expression")
            and (field(n.parent, "declarator") or field(n.parent, "left")) == n
        ]
        flags = [
            (v.type == "binary_expression" and operator(v) in COMPARE + ("||", "&&"))
            or (v.type == "unary_expression" and text(v).startswith("!"))
            for v in values
        ]
        if not any(flags) or not all(
            flag or text(v) in ("0", "1") for flag, v in zip(flags, values)
        ):
            continue
        signs = set()
        for use in fn.ids[name]:
            sign, node, summed = 1, use, False
            while node.parent.type in ("binary_expression", "parenthesized_expression"):
                parent = node.parent
                if parent.type == "binary_expression":
                    if operator(parent) not in ("+", "-"):
                        break
                    if operator(parent) == "-" and field(parent, "right") == node:
                        sign = -sign
                    summed = True
                node = parent
            compared = (
                node.parent.type == "binary_expression"
                and operator(node.parent) in COMPARE
            )
            if summed and not compared:
                signs.add(sign)
        if len(signs) == 1:
            names[name] = "carry" if signs.pop() > 0 else "borrow"
    return names


def _edits(unit, aliases, local):
    """Rename cells everywhere and locals within their own function."""
    owner = {}
    for fn in unit.funcs.values():
        span = fn.body.parent
        owner[span.start_byte, span.end_byte] = fn
    for node in walk(unit.root):
        if node.type == "subscript_expression" and (new := aliases.get(_flat(node))):
            yield node.start_byte, node.end_byte, new
        elif node.type in ("identifier", "statement_identifier"):
            fn = next(
                (f for (a, b), f in owner.items() if a <= node.start_byte < b), None
            )
            name = text(node)
            if fn and name in local.get(fn.name, ()):
                yield node.start_byte, node.end_byte, local[fn.name][name]
            elif name in aliases and not (fn and name in fn.bindings):
                yield node.start_byte, node.end_byte, aliases[name]


def _flat(node):
    return re.sub(r"\s", "", text(node))


def _values(unit, aliases, taken):
    """Carry a renamed cell's name to its enumerators and extent macros."""
    names = {}
    for key, new in aliases.items():
        for name in sorted(unit.enumerators):
            if name.startswith(key + "_"):
                names[name] = unique(stem(new) + name[len(key) :], taken)
        for suffix in ("_ORG", "_LEN"):
            if key + suffix in unit.values:
                names[key + suffix] = unique(new + suffix, taken)
    return names


def rewrite(source, header):
    """Alias each classified cell and report the machines behind the names."""
    aliases, machines = {}, {}
    taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
    unit = Unit(source, header)
    local = {}
    for fn in unit.funcs.values():
        if carried := _carries(fn):
            occupied = set(fn.ids)
            local[fn.name] = {k: unique(v, occupied) for k, v in carried.items()}
    final, carried = False, local
    while True:
        roles = Roles(unit)
        names = {k: unique(v, taken) for k, v in roles.select(final).items()}
        if not names and not carried:
            if final:
                break
            final = True
            continue
        for key, name in names.items():
            kind, kinds, values = roles.machine(key)
            machines[name] = {
                "cell": key,
                "role": kind,
                "transitions": dict(kinds),
                "values": values,
                "escapes": key in unit.escaped,
                "lines": sorted({line(n) for _, _, n in unit.evidence[key]})[:8],
            }
        names.update(_values(unit, names, taken))
        updated = splice(source, list(_edits(unit, names, carried)))
        source = format_changes(updated, source)
        header = extend_header(header, names, [])
        aliases.update(names)
        final, carried = False, {}
        unit = Unit(source, header)
    edits, values = [], {}
    for key in sorted(unit.stores):
        if legible(key) and roles.machine(key)[0] == "mode":
            for value, (action, nodes) in sorted(roles.states(key).items()):
                name = unique(f"{stem(key)}_{action}".upper(), taken)
                values[name] = text(nodes[0])
                edits.extend({(n.start_byte, n.end_byte, name) for n in nodes})
                machines.setdefault(key, {"cell": key, "role": "mode"}).setdefault(
                    "states", {}
                )[name] = value
    if edits:
        source = format_changes(splice(source, edits), source)
        header = extend_header(
            header, {}, [f"#define {name} {value}" for name, value in values.items()]
        )
    stats = {"aliases": aliases, "locals": local, "machines": machines}
    return source, header, dict(stats, states=values)
