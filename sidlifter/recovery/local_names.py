"""Name unnamed locals and parameters from what defines them and what they feed."""

from collections import defaultdict

from c_clearly import legible

from sidlifter.csyntax import macros, names as mentioned
from sidlifter.recovery.arithmetic_roles import constant
from sidlifter.recovery.global_roles import Flow, hardware
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.indirect import translation_unit
from sidlifter.recovery.layout_rewrite import format_changes, unique
from sidlifter.recovery.record_fields import unwrap
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import unnumbered
from sidlifter.recovery.traversal import arguments, field, line, text, walk

COMPARE = {
    "<": "below",
    ">": "above",
    "<=": "at_most",
    ">=": "at_least",
    "==": "equals",
    "!=": "differs_from",
}
JOIN = {
    "+": "plus",
    "-": "minus",
    "&": "and",
    "|": "or",
    "^": "xor",
    "*": "times",
    "/": "div",
    "%": "mod",
    **COMPARE,
}
WRAPPERS = ("parenthesized_expression", "cast_expression")
PORTS = ("io_write", "io_read")
CONFLICT = ("conflict",)
DEPTH = 2
TESTS = (
    "return_statement",
    "if_statement",
    "switch_statement",
    "while_statement",
    "do_statement",
    "for_statement",
)
OPERAND = {
    "&": "mask",
    "|": "set_bits",
    "^": "toggle_bits",
    "+": "offset",
    "-": "subtrahend",
}


def named(name):
    """A spelling with a meaningful word that is not a lifter helper's."""
    return bool(
        name
        and not name.startswith("CGEN_")
        and any(map(legible.meaningful, legible.words(name)))
    )


def bits(mask):
    """Describe a contiguous run of bits by its position."""
    low = (mask & -mask).bit_length() - 1
    width = mask.bit_count()
    if mask != ((1 << width) - 1) << low:
        return f"and_{mask:X}"
    if width == 1:
        return f"bit{low}"
    if low == 0:
        return f"low{width}"
    return f"high{width}" if low + width in (8, 16) else f"bits{low}_{low + width - 1}"


def scaled(op, right):
    """Describe arithmetic with a literal by the equivalent unsigned operation."""
    if op == "&":
        return bits(right) if right > 0 else None
    if op in ("<<", ">>"):
        return ("times" if op == "<<" else "div") + str(1 << right)
    if op in ("==", "!=") and right == 0:
        return "is_zero" if op == "==" else "nonzero"
    word = JOIN.get(op)
    if not word or right < 0:
        return None
    return f"{word}_{right:X}" if op in "|^" else f"{word}{right}"


def stem(name):
    """Drop the suffix of a whole read before describing a derived value."""
    return name.removesuffix("_value")


def shared(names):
    """Longest run of leading words common to every name."""
    common = []
    for words in zip(*(name.split("_") for name in names)):
        if len(set(words)) > 1:
            break
        common.append(words[0])
    return "_".join(common)


def climb(node):
    """Leave grouping and conversions, returning the operand and its consumer."""
    while node.parent.type in WRAPPERS:
        node = node.parent
    return node, node.parent


def strip(node):
    """Remove grouping and conversions around an operand."""
    while node.type in WRAPPERS:
        node = (
            field(node, "value")
            if node.type == "cast_expression"
            else node.named_children[0]
        )
    return node


def tested(whole, parent):
    """A read that only decides control flow or is returned assigns no role."""
    if parent.type in TESTS:
        return True
    if parent.type == "conditional_expression":
        return field(parent, "condition") == whole
    if parent.type == "binary_expression":
        return operator(parent) in COMPARE
    return parent.type == "unary_expression" and operator(parent) == "!"


def step(write, var):
    """The counter role of a write that only steps the binding by a literal."""
    if write.type == "update_expression":
        return "up_counter" if operator(write) == "++" else "down_counter"
    op, right = operator(write), unwrap(field(write, "right"))
    if op == "=" and right.type == "binary_expression":
        if text(unwrap(field(right, "left"))) != var:
            return None
        op, right = operator(right) + "=", unwrap(field(right, "right"))
    if op in ("+=", "-=") and right.type == "number_literal":
        return "up_counter" if op == "+=" else "down_counter"
    return None


def joined(names):
    """One name, or what the storage read whole by every definition has in common."""
    if len(names) == 1:
        return next(iter(names))
    if not names or not all(name and name.endswith("_value") for name in names):
        return None
    common = shared(map(stem, names))
    return common + "_value" if named(common) else None


def choose(roles):
    """The one name a set of consumer roles supports, what it is before how it is used."""
    kinds = {role[0] for role in roles}
    outputs = {role[1] + "_value" for role in roles if role[0] == "out"}
    identities = {
        name if kind == "as" else f"new_{name.removeprefix('stored_')}"
        for kind, name in (role for role in roles if role[0] in ("as", "new"))
    }
    if outputs or identities:
        exact = outputs if outputs and "as" not in kinds else identities
        return (
            exact.pop() if len(exact) == 1 and not (outputs and "as" in kinds) else None
        )
    if "offset" in kinds:
        return "register_offset"
    if "index" in kinds:
        tables = {r[1].removeprefix("stored_") for r in roles if r[0] == "index"}
        common = shared(tables)
        return stem(common) + "_index" if named(common) else "index"
    return next(iter(roles))[1] if len(roles) == 1 else None


class Values:
    """Name the value of an expression from the storage and operations in it."""

    def __init__(self, source, header):
        self.root, self.funcs = translation_unit(source)
        self.macros = {
            name
            for name, macro in macros(header, source).items()
            if macro.params is not None
        }
        self.symbols = Flow(source, header).symbols
        self.roles = defaultdict(dict)

    def number(self, node):
        """Value of an integer literal or of a macro defined as one."""
        return constant(node, self.symbols)

    def spelled(self, fn, name):
        """The role of a binding, or the spelling it already has."""
        return self.roles[fn.name].get(name, name)

    def leaf(self, fn, node):
        """Name a read of storage or of a named value: (name, whole read)."""
        if node.type == "identifier" and self.number(node) is None:
            name, local = self.spelled(fn, text(node)), text(node) in fn.bindings
            name = unnumbered(name) if local else name
            return (name, not local) if named(name) else None
        if node.type == "subscript_expression":
            table = unwrap(field(node, "argument"))
            if table.type == "identifier" and text(table) not in fn.bindings:
                return (text(table), True) if named(text(table)) else None
        if node.type == "field_expression":
            return text(field(node, "field")), True
        if node.type == "call_expression":
            name = text(field(node, "function"))
            if named(name) and name in self.macros:
                return name.removeprefix("read_"), True
            if named(name) and (name in self.funcs or name in fn.params):
                return name + "_result", False
        return None

    def half(self, fn, node):
        """A byte taken from a local word: its low or its high half."""

        def word(inner):
            decls = fn.bindings.get(text(inner), ())
            return (
                inner.type == "identifier"
                and len(decls) == 1
                and text(field(decls[0], "type")) == "uint16_t"
            )

        if node.type == "cast_expression" and text(field(node, "type")) == "uint8_t":
            inner = unwrap(field(node, "value"))
            return (inner, "lo") if word(inner) else None
        if node.type == "binary_expression" and operator(node) == ">>":
            inner = unwrap(field(node, "left"))
            if word(inner) and self.number(unwrap(field(node, "right"))) == 8:
                return inner, "hi"
        return None

    def operand(self, fn, node):
        """Name an operand of one operation, looking through value-preserving casts."""
        node = unwrap(node)
        part = self.half(fn, node)
        if part:
            inner = self.leaf(fn, part[0])
            return inner and f"{stem(inner[0])}_{part[1]}"
        inner = self.leaf(fn, strip(node))
        return inner and stem(inner[0])

    def stored(self, fn, node):
        """Name the storage an operand reads whole."""
        got = self.leaf(fn, strip(unwrap(node)))
        return got and got[1] and stem(got[0])

    def word(self, fn, left, right):
        """A little-endian word assembled from a low byte and a shifted high byte."""
        for low, high in ((left, right), (right, left)):
            high = strip(high)
            if (
                high.type != "binary_expression"
                or operator(high) != "<<"
                or self.number(unwrap(field(high, "right"))) != 8
            ):
                continue
            names = [self.operand(fn, n) for n in (low, field(high, "left"))]
            if not all(names):
                continue
            parts = [name.split("_") for name in names]
            for part, tag in zip(parts, ("lo", "hi")):
                if tag in part:
                    part.remove(tag)
            if parts[0] == parts[1] and parts[0]:
                return "_".join(parts[0]) + "_word"
        return None

    def carry(self, fn, node):
        """A sum compared with one of its own addends is the carry out."""
        total, addend = (unwrap(field(node, side)) for side in ("left", "right"))
        if operator(node) != "<" or fn.writes[text(total)]:
            return None
        for decl in fn.nodes["init_declarator"]:
            init = unwrap(field(decl, "value"))
            if (
                text(field(decl, "declarator")) == text(total)
                and init.type == "binary_expression"
                and operator(init) == "+"
                and text(addend)
                in (text(unwrap(field(init, side))) for side in ("left", "right"))
            ):
                name = self.operand(fn, total)
                return name and name + "_carry"
        return None

    def shifted(self, fn, node):
        """A named operand shifted right by a literal: its name and the shift."""
        node = strip(node)
        if node.type != "binary_expression" or operator(node) != ">>":
            return None
        name = self.operand(fn, unwrap(field(node, "left")))
        shift = self.number(unwrap(field(node, "right")))
        return (name, shift) if name and shift is not None else None

    def derived(self, fn, node):  # pylint: disable=too-many-return-statements
        """Name one operation applied to named operands."""
        if self.half(fn, node):
            return self.operand(fn, node)
        if node.type == "unary_expression":
            inner = self.operand(fn, field(node, "argument"))
            word = {"-": "negated", "~": "inverted", "!": "is_zero"}.get(operator(node))
            return inner and word and f"{inner}_{word}"
        if node.type != "binary_expression":
            return None
        op = operator(node)
        left, right = (unwrap(field(node, side)) for side in ("left", "right"))
        if op == "|" and (name := self.word(fn, left, right)):
            return name
        if name := self.carry(fn, node):
            return name
        if op == "+" and strip(right).type == "unary_expression":
            inner = strip(right)
            if operator(inner) == "-":
                op, right = "-", unwrap(field(inner, "argument"))
        first, value = self.operand(fn, left), self.number(right)
        if value is None and self.number(left) is not None and op in "+&|^*":
            first, value = self.operand(fn, right), self.number(left)
        if op == "&" and value is not None and (field_ := self.shifted(fn, left)):
            return f"{field_[0]}_{bits(value << field_[1])}"
        if op == "-" and self.number(left) is not None:
            second = self.operand(fn, right)
            return second and f"{second}_from_{self.number(left)}"
        if not first:
            return None
        if value is not None:
            suffix = scaled(op, value)
            return suffix and f"{first}_{suffix}"
        second = self.operand(fn, right)
        return second and op in JOIN and f"{first}_{JOIN[op]}_{second}"

    def expression(self, fn, node, argument=False):
        """Name the value of a defining expression."""
        node = unwrap(node)
        while node.type == "cast_expression" and not self.half(fn, node):
            node = unwrap(field(node, "value"))
        got = self.leaf(fn, node)
        if not got:
            return self.derived(fn, node)
        name, whole = got
        if whole:
            return stem(name) + "_value"
        return name if argument or node.type != "identifier" else name + "_copy"


class Names(Values):
    """Solve names for every unnamed scalar binding of a translation unit."""

    def __init__(self, source, header):
        super().__init__(source, header)
        self.evidence = defaultdict(dict)
        self.depth = defaultdict(dict)
        self.calls = defaultdict(list)
        self.outputs = {}
        flow = Flow(source, header)
        for fn in self.funcs.values():
            self.outputs[fn.name] = dict(hardware(fn, flow.symbols, flow.lanes))
            for call in fn.nodes["call_expression"]:
                self.calls[text(field(call, "function"))].append((fn, call))
        self.escaped = {
            text(n)
            for n in walk(self.root)
            if n.type == "identifier"
            and text(n) in self.funcs
            and n.parent.type not in ("call_expression", "function_declarator")
        }
        pending = [
            (fn.name, var)
            for fn in self.funcs.values()
            for var, decls in fn.bindings.items()
            if legible.opaque({var})
            and len(decls) == 1
            and fn.unique_scalar(var, text(field(decls[0], "type")))
        ]
        self.group = {key: key for key in pending}
        for name, sites in self.calls.items():
            callee = self.funcs.get(name)
            for caller, call in sites if callee and name not in self.escaped else ():
                for param, arg in zip(callee.params, arguments(call)):
                    self.join((name, param), (caller.name, text(arg)))
        for fn in self.funcs.values():
            for kind, left in (
                ("init_declarator", "declarator"),
                ("assignment_expression", "left"),
            ):
                for node in fn.nodes[kind]:
                    value = field(
                        node, "value" if kind == "init_declarator" else "right"
                    )
                    if value and (kind == "init_declarator" or operator(node) == "="):
                        self.join(
                            (fn.name, text(field(node, left))),
                            (fn.name, text(unwrap(value))),
                        )
        self.members = defaultdict(list)
        for key in pending:
            self.members[self.find(key)].append(key)

    def find(self, key):
        """Representative of the bindings one value passes through unchanged."""
        while self.group[key] != key:
            self.group[key] = key = self.group[self.group[key]]
        return key

    def join(self, first, second):
        """A bare argument and its parameter hold the same value."""
        if first in self.group and second in self.group:
            self.group[self.find(first)] = self.find(second)

    def same(self, fn, name, other):
        """Whether two bindings were joined by argument passing."""
        keys = (fn.name, name), other
        return (
            all(k in self.group for k in keys) and len(set(map(self.find, keys))) == 1
        )

    def definitions(self, fn, var):
        """Every expression that can supply the value, with the scope spelling it."""
        own = fn.name, var
        for decl in fn.nodes["init_declarator"]:
            value = field(decl, "value")
            if text(field(decl, "declarator")) == var:
                if not self.same(fn, text(unwrap(value)), own):
                    yield fn, value
        for write in fn.writes[var]:
            plain = write.type == "assignment_expression" and operator(write) == "="
            value = field(write, "right") if plain else None
            if not step(write, var) and not (
                value and self.same(fn, text(unwrap(value)), own)
            ):
                yield fn, value
        if var in fn.params:
            index = fn.params.index(var)
            if fn.name in self.escaped or not self.calls[fn.name]:
                yield fn, None
            for caller, call in self.calls[fn.name]:
                args = arguments(call)
                arg = args[index] if index < len(args) else None
                if arg is None or not self.same(caller, text(arg), (fn.name, var)):
                    yield caller, arg

    def operations(self, scope, node):
        """Count the operations a definition's name already describes."""

        def operands(part):
            if part.type == "identifier":
                yield part
            children = part.named_children
            if part.type in ("subscript_expression", "call_expression"):
                children = children[:1]
            for child in children:
                yield from operands(child)

        own = self.leaf(scope, strip(unwrap(node))) is None
        return own + sum(self.depth[scope.name].get(text(n), 0) for n in operands(node))

    def defined(self, members):
        """The name all definitions of a value give it, beside one literal default."""
        found, literals, depth = set(), set(), 0
        for name, var in members:
            fn = self.funcs[name]
            if any(step(write, var) for write in fn.writes[var]):
                return None
            for scope, node in self.definitions(fn, var):
                value = node and self.number(strip(unwrap(node)))
                if value is not None:
                    literals.add(value)
                    continue
                found.add(node and self.expression(scope, node, scope is not fn))
                depth = max(depth, node and self.operations(scope, node) or 0)
        role = joined(found)
        if not role or depth > DEPTH or len(literals) > 1:
            return None
        for name, var in members:
            self.depth[name][var] = depth
        return role + "".join(f"_or_{value}" for value in literals)

    def counted(self, members):
        """A value every write of which steps it one way is a counter."""
        steps = {
            step(write, var)
            for name, var in members
            for write in self.funcs[name].writes[var]
        }
        return steps.pop() if len(steps) == 1 and None not in steps else None

    def passed(self, fn, var, call, index):
        """The role an argument has in its callee."""
        name = text(field(call, "function"))
        callee = self.funcs.get(name)
        if not callee or index >= len(callee.params):
            return CONFLICT
        param = callee.params[index]
        if self.same(fn, var, (name, param)):
            return None
        role = self.spelled(callee, param)
        return ("as", role) if named(role) else CONFLICT

    def copied(self, fn, parent, whole, var):
        """The role given by storing the whole value somewhere."""
        if parent.type == "init_declarator" and field(parent, "value") == whole:
            left = field(parent, "declarator")
        elif parent.type == "assignment_expression" and operator(parent) == "=":
            left = unwrap(field(parent, "left"))
            if text(left) != var and field(parent, "right") != whole:
                return ()
        else:
            return ()
        if left.type == "identifier" and text(left) in fn.bindings:
            if self.same(fn, var, (fn.name, text(left))):
                return None
            role = self.spelled(fn, text(left))
            return ("as", role) if named(role) else CONFLICT
        got = self.leaf(fn, left)
        return ("new", stem(got[0])) if got else None

    def consumed(
        self, fn, var, whole, inner, parent
    ):  # pylint: disable=too-many-return-statements
        """The role of an operand of a subscript, a call or one operation."""
        if parent.type == "subscript_expression" and field(parent, "index") == inner:
            return ("index", text(unwrap(field(parent, "argument"))))
        if parent.type == "argument_list" and parent.parent.type == "call_expression":
            call = parent.parent
            name, index = text(field(call, "function")), arguments(call).index(inner)
            if name in PORTS and index == 0:
                return ("offset",) if inner != whole else CONFLICT
            if name in PORTS:
                role = self.outputs[fn.name].get(whole)
                return ("out", role) if role else CONFLICT
            if name in self.macros and named(name):
                return ("index", name.removeprefix("read_"))
            return self.passed(fn, var, call, index) if inner == whole else CONFLICT
        host = whole.parent
        if host.type == "binary_expression" and operator(host) in OPERAND:
            other = field(host, "right" if field(host, "left") == whole else "left")
            name = self.stored(fn, other)
            if name and (operator(host) != "-" or field(host, "right") == whole):
                return ("operand", f"{name}_{OPERAND[operator(host)]}")
        return ()

    def use(self, fn, var, node):  # pylint: disable=too-many-return-statements
        """Classify one read of a binding by what consumes it."""
        whole, parent = climb(node)
        if tested(whole, parent):
            return None
        role = self.copied(fn, parent, whole, var)
        if role != ():
            return role
        inner = whole
        while (
            parent.type == "binary_expression"
            and operator(parent) in "+-"
            and (operator(parent) == "+" or field(parent, "left") == inner)
        ):
            inner, parent = climb(parent)
        role = self.consumed(fn, var, whole, inner, parent)
        if role != ():
            return role
        while node.parent.type != "compound_statement":
            node = node.parent
            if node.type == "update_expression" or (
                node.type == "assignment_expression"
                and text(unwrap(field(node, "left"))) == var
            ):
                return None
        return CONFLICT

    def reads(self, fn, var):
        """Occurrences that read the binding rather than declare or assign it."""
        written = {
            unwrap(field(w, "left") or field(w, "argument")) for w in fn.writes[var]
        }
        declared = fn.bindings[var][0]
        for node in fn.ids[var]:
            holder = node.parent
            binds = holder == declared or (
                holder.type == "init_declarator" and field(holder, "declarator") == node
            )
            if not binds and node not in written:
                yield node

    def used(self, members, partial=False):
        """The role the consumers of a value agree on; with `partial`, those that
        assign one, the rest taken to say nothing."""
        roles = {
            self.use(self.funcs[name], var, node)
            for name, var in members
            for node in self.reads(self.funcs[name], var)
        } - {None}
        if partial:
            roles.discard(CONFLICT)
        elif CONFLICT in roles or "operand" in {role[0] for role in roles}:
            return None
        return choose(roles) if roles else None

    def solve(self):
        """Exhaust each kind of evidence before the next: a name is evidence for others."""
        finders = (
            ("uses", self.used),
            ("definitions", self.defined),
            ("some uses", lambda members: self.used(members, True)),
            ("steps", self.counted),
        )
        pending = dict(self.members)
        level = 0
        while level < len(finders):
            kind, find = finders[level]
            level += 1
            for key, members in list(pending.items()):
                role = find(members)
                if not role or not named(role):
                    continue
                level = 0
                del pending[key]
                for name, var in members:
                    self.roles[name][var] = role
                    self.evidence[name][var] = {
                        "role": role,
                        "from": kind,
                        "line": line(self.funcs[name].bindings[var][0]),
                    }
        return self.roles

    def prototypes(self, mapping):
        """Spell the parameters of each declaration as its definition does."""
        for node in self.root.named_children:
            for decl in walk(node) if node.type == "declaration" else ():
                if decl.type != "function_declarator":
                    continue
                fn = self.funcs.get(text(field(decl, "declarator")))
                params = [
                    field(p, "declarator")
                    for p in field(decl, "parameters").named_children
                    if p.type == "parameter_declaration"
                ]
                if not fn or len(params) != len(fn.params):
                    continue
                for ident, name in zip(params, fn.params):
                    new = mapping.get(fn.name, {}).get(name, name)
                    if ident is not None and ident.type == "identifier":
                        if text(ident) != new:
                            yield ident.start_byte, ident.end_byte, new


def scopes(fn, taken):
    """Give each block's declaration of a repeated name a spelling of its own.

    Yields ``(node, spelling, name)`` for every occurrence bound by a
    declaration after the first; a name some occurrence of which no
    declaration's block encloses is left alone."""
    for var, decls in fn.bindings.items():
        if len(decls) < 2 or any(d.type != "declaration" for d in decls):
            continue
        blocks = []
        for decl in decls:
            block = decl.parent
            while block.type not in ("compound_statement", "for_statement"):
                block = block.parent
            blocks.append((block.end_byte - block.start_byte, decl, block))
        blocks.sort(key=lambda item: item[0])
        owners = [
            next(
                (
                    index
                    for index, (_, decl, block) in enumerate(blocks)
                    if decl.start_byte <= node.start_byte < block.end_byte
                ),
                None,
            )
            for node in fn.ids[var]
        ]
        if None in owners:
            continue
        spelled = {index: unique(var, taken) for index in sorted(set(owners))[1:]}
        for node, owner in zip(fn.ids[var], owners):
            if owner in spelled:
                yield node, spelled[owner], var


def split(source, header):
    """Rename block-scoped redeclarations apart: ``{function: {spelling: name}}``."""
    funcs = translation_unit(source)[1]
    taken = mentioned(source, header)
    origins, edits = defaultdict(dict), []
    for fn in funcs.values():
        for node, spelling, name in scopes(fn, taken):
            origins[fn.name][spelling] = name
            edits.append((node.start_byte, node.end_byte, spelling))
    return splice(source, edits), origins


def rewrite(source, header):
    """Rename bindings in place: a local's spelling never reaches the object.

    Declarations of one name in several blocks are solved as separate
    bindings; those given the same role share its spelling again, and those
    given none keep the name they had."""
    original = source
    source, origins = split(source, header)
    names = Names(source, header)
    roles = names.solve()
    bodies = [(fn.body.start_byte, fn.body.end_byte) for fn in names.funcs.values()]
    outside = splice(source, [(start, end, "") for start, end in bodies])
    taken = mentioned(outside, header)
    edits, mapping = [], {}
    for fn in names.funcs.values():
        occupied = taken | mentioned(text(fn.body))
        origin = origins[fn.name]
        spelled = {}
        for var, role in roles[fn.name].items():
            key = origin.get(var, var), role
            if key not in spelled:
                spelled[key] = unique(role, occupied)
            mapping.setdefault(fn.name, {})[var] = spelled[key]
        edits.extend(
            (n.start_byte, n.end_byte, new)
            for var, new in {**origin, **mapping.get(fn.name, {})}.items()
            for n in fn.ids[var]
        )
    edits.extend(names.prototypes(mapping))
    result = format_changes(splice(source, edits), original) if edits else original
    return (
        result,
        header,
        {
            "locals": mapping,
            "evidence": dict(names.evidence),
        },
    )
