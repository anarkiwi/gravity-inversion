"""Classify persistent cells as machines and name them by transitions and uses."""

from collections import Counter, defaultdict
from functools import cache

from c_clearly.legible import opaque

from sidlifter.csyntax import names as mentioned, numbered
from sidlifter.recovery.cellflow import (
    COMPARE,
    Unit,
    addends,
    displacement,
    legible,
    named,
    stem,
    without,
)
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.layout_rewrite import extend_header, format_changes, unique
from sidlifter.recovery.record_fields import FILTER, VOICE, unwrap
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import unnumbered
from sidlifter.recovery.traversal import field, line, text, walk

MOVING = ("countdown", "counter")


def _register(address):
    """Spell the SID register at a literal address."""
    offset = address - 0xD400
    if 0 <= offset < 21:
        return f"SID_V{offset // 7 + 1}_{VOICE[offset % 7].upper()}"
    return "SID_" + FILTER[offset - 21].upper() if 21 <= offset <= 24 else None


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
    name = stem(name)
    while (
        short := name.removesuffix("_lo").removesuffix("_base").removesuffix("_addr")
    ) != name:
        name = short
    return name if legible(name) else None


def column_layout(name):
    """The layout of a recovered column, any other name itself."""
    layout = without(unnumbered(name), "field", "col")
    return name if layout == unnumbered(name) else layout


class Roles:
    """Select one proven role per anonymous cell from its transitions and uses."""

    def __init__(self, unit):
        self.unit = unit
        self.facts = unit.facts

    def _names(self, uses, part=None):
        """Split the cells an evidence class refers to by whether they are named."""
        found = {
            use.target
            for use in uses
            if isinstance(use.target, str) and (part is None or use.how in part)
        }
        names = {named(k) for k in found if legible(k)}
        return names, any(not legible(k) for k in found)

    def kind(self, key):
        """Separate named constants and indexed read-only tables from state."""
        if key in self.unit.layout.values:
            return "constant"
        indexed = self.facts.indexes.get(key) and self.unit.layout.constant(key)
        return "table" if indexed else "cell"

    def machine(self, key):
        """Summarize the transition kinds, strides and values of one cell."""
        stores = [site[2] for site in self.facts.stores.get(key, ())]
        kinds = Counter(change[0] for change in stores)
        strides = {change[1] for change in stores if change[0] == "step"}
        values = {change[1] for change in stores if change[0] == "set"}
        values |= {
            use.target[1]
            for use in self.facts.evidence.get(key, ())
            if use.kind == "test" and use.how == "whole" and use.target[1]
        }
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
        origin = self.unit.layout.values.get(key + "_ORG")
        found = set()
        for value in self.facts.indexes.get(key, ()):
            words = {_word(term) for _, term in addends(value) if term[0] != "k"}
            found.add((words.pop() if len(words) == 1 else None, displacement(value)))
        if origin is None or len(found) != 1 or not next(iter(found))[0]:
            return None
        cursor, offset = found.pop()
        return cursor, (offset + origin) & 0xFFFF

    def candidates(self, key):
        """Yield ``(name, pending)`` per evidence class, strongest first."""
        kind = self.kind(key)
        role = self.machine(key)[0]
        operand = self.operand(key) if kind == "table" else None
        by = defaultdict(list)
        for use in self.facts.evidence.get(key, ()):
            by[use.kind].append(use)

        def one(names, cell, constant=None, table=None):
            if operand and table:
                table = operand[0] + "_" + table.removesuffix("_table")
            suffix = {"cell": cell, "constant": constant, "table": table}[kind]
            name = next(iter(names), "")
            if len(names) != 1 or suffix is None or not name.isidentifier():
                return None
            half = name[-2:]
            if operand and half in ("lo", "hi"):
                own = {f"{operand[0]}_{word}_{half}" for word in ("base", "addr")}
                name = "redirect_" + half if name in own else name
            return suffix.replace("@", name)

        if kind == "constant" and by["address"]:
            yield _register(self.unit.layout.values[key]), False
            return
        yield from self._values(key, by, role, one)
        yield from self._flows(by, role, one)
        if by["test"] and kind != "table":
            yield self._gate(key, by["test"], role, one)
        if role in MOVING and by["test"]:
            yield role, False
        if operand:
            yield f"{operand[0]}_operand{operand[1]}", False

    def _values(self, key, by, role, one):
        """Roles of the value itself: its register, source and word half."""
        sinks = {use.target for use in by["sid"] if use.how != "sum"}
        if all(use.how == "bits" for use in by["sid"]):
            sinks = {name + "_bits" for name in sinks}
        cell = f"@_{role}" if role in MOVING + ("accumulator",) else "stored_@"
        yield one(sinks, cell, "@_value", "@_table"), False
        stores = [site[2] for site in self.facts.stores.get(key, ())]
        loads = {change[1] for change in stores if change[0] == "load"}
        if loads and all(c[0] in ("load", "set", "restore") for c in stores):
            names = {named(k) for k in loads if legible(k)}
            yield one(names, "stored_@"), any(not legible(k) for k in loads)
        for half, suffix in (("low", "@_base_lo"), ("high", "@_base_hi")):
            if by["index"] and all(use.how == half for use in by["index"]):
                names, pending = self._names(by["index"])
                names = {column_layout(n) for n in names}
                yield one(names, suffix), pending
        names, pending = self._names(by["pair"])
        names = {name[:-2] + "hi" for name in names if name.endswith("_lo")}
        yield one(names, "stored_@"), pending

    def _flows(self, by, role, one):
        """Roles taken from the named cell a value is copied, added or compared to."""
        names, pending = self._names(by["store"], ("whole",))
        names = {
            (
                unnumbered(name).removesuffix("_source")
                if unnumbered(name).endswith("_source")
                else name
            )
            for name in names
        }
        if any("countdown" in name or "counter" in name for name in names):
            yield one(names, "@_source", "@_reload", "@_table"), pending
        else:
            yield one(names, "stored_@", "@_preset", "@_table"), pending
        names, pending = self._names(by["index"], ("whole", "sum"))
        constant = "@_base" if all(u.how == "sum" for u in by["index"]) else "@_index"
        yield one(names, "@_pos" if role in MOVING else "@_index", constant), pending
        names, pending = self._names(by["store"], ("sum",))
        feedback = any(
            site[1] == use.node and site[2][0] in ("step", "accumulate")
            for use in by["store"]
            for site in self.facts.stores.get(use.target, ())
        )
        suffix = "@_step" if feedback else "@_offset"
        yield one(names, suffix, suffix, suffix + "_table"), pending
        yield from self._related(by, one)

    def _related(self, by, one):
        """Roles from the one named value a cell is compared or co-indexed with."""
        whole = [use for use in by["relate"] if use.how == "whole"]
        cells = [u._replace(target=u.target[1]) for u in whole if u.target[0] == "c"]
        names, pending = self._names(cells)
        local = {u.target[1] for u in whole if u.target[0] == "l"}
        names |= {stem(name).removesuffix("_value") for name in local}
        if len(cells) == len(whole) or all(map(legible, local)):
            equal = whole and all(operator(u.node) in ("==", "!=") for u in whole)
            suffix = "@_match" if equal else "@_limit"
            yield one(names, suffix, suffix, suffix + "_table"), pending
        beside = set()
        sums = [
            use
            for use in by["index"]
            if use.how == "sum" and use.node.type == "subscript_expression"
        ]
        for use in sums:
            terms = addends(self.unit.term(use.fn, field(use.node, "index")))
            beside |= {t[1] for _, t in terms if t[0] in ("c", "l", "?")}
        if sums and len(sums) == len(by["index"]) and all(map(legible, beside)):
            names = {stem(name).removesuffix("_value") for name in beside}
            yield one(names, None, "@_table_org"), False

    def _gate(self, key, tests, role, one):
        """Role of a tested cell: what its guards decide."""
        gates = [self.unit.gated(use.fn, use.node) for use in tests]
        sids = set().union(*(gate[0] for gate in gates))
        stored = set().union(*(gate[1] for gate in gates))
        pending = any(not legible(k) for k in stored if k != key)
        gate = self.unit.summary(sids, stored, key)
        suffix = role if role in MOVING + ("mode",) else "flag"
        return one({gate} - {None}, "@_" + suffix, "@_enable"), pending and not sids

    def states(self, key):
        """Name the literals a mode is compared with by what each arm performs.

        Returns ``{value: (action, literal nodes)}`` over guards and stores.
        """
        actions, sites = defaultdict(set), defaultdict(list)
        for use in self.facts.evidence.get(key, ()):
            node = use.node
            if (use.kind, use.how, node.type) != ("test", "whole", "binary_expression"):
                continue
            literal = [n for n in node.named_children if n.type == "number_literal"]
            guard = node.parent.parent
            if operator(node) not in ("==", "!=") or not literal:
                continue
            arm = guard.type == "if_statement" and field(
                guard, "consequence" if operator(node) == "==" else "alternative"
            )
            span = [(arm.start_byte, arm.end_byte)] if arm else []
            actions[use.target[1]].add(
                self.unit.action(use.fn, span, key) if span else None
            )
            sites[use.target[1]].append(literal[0])
        for _, node, change in self.facts.stores.get(key, ()):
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
        for key in sorted(set(self.facts.evidence) | set(self.facts.stores)):
            bases = {displacement(v) for v in self.facts.indexes.get(key, ())}
            if legible(key) or len(bases) > 1:
                continue
            for name, pending in self.candidates(key):
                if name and legible(name):
                    names[key] = name
                if name or (pending and not final):
                    break
        state = {k: v for k, v in names.items() if self.kind(k) != "table"}
        return state if final and state else names

    def report(self, key):
        """Describe the machine behind one named cell."""
        role, kinds, values = self.machine(key)
        uses = self.facts.evidence.get(key, ())
        return {
            "cell": key,
            "role": role,
            "transitions": dict(kinds),
            "values": values,
            "escapes": key in self.facts.escaped,
            "lines": sorted({line(use.node) for use in uses})[:8],
        }


def machines(source, header, entry="cgen_play"):
    """Report the machine of every cell that play stores or tests."""
    roles = Roles(Unit(source, header, entry))
    keys = sorted(set(roles.facts.stores) | set(roles.facts.evidence))
    found = {key: roles.report(key) for key in keys if roles.kind(key) == "cell"}
    for key, machine in found.items():
        if machine["role"] == "mode":
            machine["states"] = {v: a for v, (a, _) in roles.states(key).items()}
    return found


def _definitions(fn, name):
    """Every value assigned to a local, by declaration or store."""
    for node in fn.ids[name]:
        parent = node.parent
        if parent.type in ("init_declarator", "assignment_expression") and node == (
            field(parent, "declarator") or field(parent, "left")
        ):
            yield unwrap(field(parent, "value") or field(parent, "right"))


def _sign(fn, name):
    """The signs with which sums consume a local, sums merely compared aside."""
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
        parent = node.parent
        compared = parent.type == "binary_expression" and operator(parent) in COMPARE
        if summed and not compared:
            signs.add(sign)
    return signs


def _carries(fn):
    """Name comparison results by the sign with which sums consume them."""
    names = {}
    for name, decls in fn.bindings.items():
        if not opaque([name]) or numbered(name, "v") or len(decls) != 1:
            continue
        values = list(_definitions(fn, name))
        flags = [
            (v.type == "binary_expression" and operator(v) in COMPARE + ("||", "&&"))
            or (v.type == "unary_expression" and text(v).startswith("!"))
            for v in values
        ]
        literal = all(f or text(v) in ("0", "1") for f, v in zip(flags, values))
        signs = _sign(fn, name)
        if any(flags) and literal and len(signs) == 1:
            names[name] = "carry" if signs.pop() > 0 else "borrow"
    return names


def _edits(unit, aliases, local):
    """Rename cells everywhere and locals within their own function."""
    owner = {}
    for fn in unit.funcs.values():
        span = fn.body.parent
        owner[span.start_byte, span.end_byte] = fn
    for node in walk(unit.root):
        flat = "".join(text(node).split())
        if node.type == "subscript_expression" and flat in aliases:
            yield node.start_byte, node.end_byte, aliases[flat]
        elif node.type in ("identifier", "statement_identifier"):
            fn = next(
                (f for (a, b), f in owner.items() if a <= node.start_byte < b), None
            )
            if fn and flat in local.get(fn.name, ()):
                yield node.start_byte, node.end_byte, local[fn.name][flat]
            elif flat in aliases and not (fn and flat in fn.bindings):
                yield node.start_byte, node.end_byte, aliases[flat]


@cache
def _argued(unit):
    """Cells declared in the source that some accessor takes as an argument.

    An alias there would expand inside the argument and hide the new name.
    """
    declared = {
        text(part)
        for node in unit.root.named_children
        if node.type == "declaration"
        for part in walk(node)
        if part.type == "identifier"
    }
    found = set()
    for fn in unit.funcs.values():
        for call in fn.nodes["call_expression"]:
            if text(field(call, "function")) in unit.layout.accessors:
                found |= {text(n) for n in walk(call) if n.type == "identifier"}
    return found & declared


def _related(unit, aliases, taken):
    """Carry a renamed cell's name to its enumerators and extent macros."""
    names = {}
    for key, new in aliases.items():
        for name in sorted(unit.layout.enumerators):
            if name.startswith(key + "_"):
                names[name] = unique(stem(new) + name[len(key) :], taken)
        for suffix in ("_ORG", "_LEN"):
            if key + suffix in unit.layout.values:
                names[key + suffix] = unique(new + suffix, taken)
    return names


def _states(roles, taken, found):
    """Replace the literals of each mode with macros named by their arms."""
    edits, values = set(), {}
    for key in sorted(roles.facts.stores):
        if not legible(key) or roles.machine(key)[0] != "mode":
            continue
        for value, (action, nodes) in sorted(roles.states(key).items()):
            name = unique(f"{stem(key)}_{action}".upper(), taken)
            values[name] = text(nodes[0])
            edits.update((n.start_byte, n.end_byte, name) for n in nodes)
            machine = found.setdefault(key, roles.report(key))
            machine.setdefault("states", {})[name] = value
    return sorted(edits), values


def rewrite(source, header):
    """Alias each classified cell and report the found behind the names."""
    aliases, found = {}, {}
    taken = mentioned(source, header)
    unit = Unit(source, header)
    local = {}
    for fn in unit.funcs.values():
        used = set(fn.ids) | taken
        if flags := {k: unique(v, used) for k, v in _carries(fn).items()}:
            local[fn.name] = flags
    final, carried = False, local
    while True:
        roles = Roles(unit)
        chosen = roles.select(final).items()
        names = {k: unique(v, taken) for k, v in chosen if k not in _argued(unit)}
        if not names and not carried:
            if final:
                break
            final = True
            continue
        found.update({name: roles.report(key) for key, name in names.items()})
        names.update(_related(unit, names, taken))
        updated = splice(source, list(_edits(unit, names, carried)))
        source = format_changes(updated, source)
        header = extend_header(header, names, [])
        aliases.update(names)
        final, carried = False, {}
        unit = Unit(source, header)
    edits, values = _states(roles, taken, found)
    if edits:
        source = format_changes(splice(source, edits), source)
        defines = [f"#define {name} {value}" for name, value in values.items()]
        header = extend_header(header, {}, defines)
    stats = {"aliases": aliases, "locals": local, "machines": found}
    return source, header, dict(stats, states=values)
