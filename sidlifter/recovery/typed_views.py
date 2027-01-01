"""Recover fixed and indexed byte views of shared generated storage."""

from collections import Counter, defaultdict
from sidlifter.csyntax import (
    blocks as declared_blocks,
    defines,
    integer,
    names as mentioned,
)
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.layout_types import pointer, binding, declare
from sidlifter.recovery.layout_rewrite import unique, format_changes
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.traversal import parse, field, text, walk
from sidlifter.recovery.valuesets import ValueSets

POINTERS = {
    "both": (True, False),
    "indexed": (True,),
    "fixed": (False,),
    "rows": (False,),
}


def number(value, constants):
    """Resolve integer literals and simple macro aliases."""
    literal = integer(value)
    return constants.get(value) if literal is None else literal


class Storage:
    """Map byte views to offsets in their original backing array."""

    def __init__(self, header, blocks, root=None):
        self.defs = defines(header)
        declared = dict(declare(root, {})) if root else {}
        bytes_of = {
            kind: {
                name
                for name, item in declared.items()
                if item["kind"] == kind and item["type"] == "uint8_t"
            }
            for kind in ("scalar", "array")
        }
        self.scalars, self.tables = bytes_of["scalar"], bytes_of["array"]
        self.values = {}
        for name, value in self.defs.items():
            val = number(value.strip(), self.values)
            if val is not None:
                self.values[name] = val
        self.blocks = {
            b: self.values[b + "_LEN"]
            for b in declared_blocks(header).intersection(blocks)
            if b + "_LEN" in self.values
        }

    def contains(self, block, pos):
        """Check the pointer initializer lies inside the declared array."""
        return 0 <= pos < self.blocks[block]

    def resolve(self, name):
        """Track original address separately from packed storage offset."""
        seen = set()
        offset = 0
        while name not in seen:
            seen.add(name)
            if name in self.blocks:
                return name, offset
            value = self.defs.get(name, "").strip()
            if value.isidentifier():
                name = value
                continue
            spec = pointer(value)
            if not spec or spec.cast:
                break
            name, delta, label, _ = spec
            if delta is not None:
                offset += delta
            elif label + "_ORG" in self.values and name + "_ORG" in self.values:
                offset += self.values[label + "_ORG"] - self.values[name + "_ORG"]
            else:
                break
        return None


def affine(node, constants, indices, exact=None):
    """Return displacement, byte index and stride for a single positive term.

    `indices` holds the names of byte operands, or decides it per node, and
    `exact` decides whether a conversion keeps every value of its operand."""
    if node.type == "parenthesized_expression" or (
        exact and node.type == "cast_expression" and exact(node)
    ):
        return affine(node.named_children[-1], constants, indices, exact)
    name = text(node)
    if indices(node) if callable(indices) else name in indices:
        return 0, " ".join(name.split()), 1
    val = number(name, constants)
    if val is not None:
        return val, None, 0
    if node.type != "binary_expression":
        return None
    left = affine(field(node, "left"), constants, indices, exact)
    right = affine(field(node, "right"), constants, indices, exact)
    if not left or not right or (left[1] and right[1]):
        return None
    return combine(operator(node), left, right)


def combine(op, left, right):
    """Compose one unsigned byte term with a constant."""
    a, x, s = left
    b, y, t = right
    disjoint = (a, s, b & 0xFF) == (0, 1, 0) or (b, t, a & 0xFF) == (0, 1, 0)
    if op == "+" or (op == "|" and disjoint and min(a, b) >= 0):
        return a + b, x or y, s + t
    if op == "-" and not y:
        return a - b, x, s
    if op == "*" and y:
        a, x, s = right
        b = left[0]
    if x and a == 0 and s == 1:
        if op == "*" and 1 <= b <= 128:
            return 0, x, b
        if op == "<<" and 0 <= b <= 7:
            return 0, x, 1 << b
    return None


def operands(fn, storage, local):
    """Decide whether an operand is one unsigned byte: a byte variable, a
    conversion to one, or an element of byte storage."""

    def spelled(name, names):
        return name in names or storage.defs.get(name) in names

    def stored(node):
        name = text(node)
        return name not in local and (
            storage.resolve(name) or spelled(name, storage.tables)
        )

    def byte(node):
        name = text(node)
        if node.type == "identifier":
            decls = fn.bindings.get(name)
            if decls:
                return len(decls) == 1 and text(field(decls[0], "type")) == "uint8_t"
            return spelled(name, storage.scalars)
        if node.type == "cast_expression":
            return text(field(node, "type")) == "uint8_t"
        return node.type == "subscript_expression" and bool(
            stored(field(node, "argument"))
        )

    return byte


def accesses(fn, storage, ranges=None):
    """Only remove a narrowing cast if the entire indexed range fits."""
    local = {
        binding(n)
        for kind in ("declaration", "parameter_declaration")
        for decl in fn.nodes[kind]
        for n in decl.children_by_field_name("declarator")
    }
    indices = operands(fn, storage, local)

    def exact(cast):
        return (
            ranges is not None
            and text(field(cast, "type")) == "uint8_t"
            and ranges.exact(fn, cast)
        )

    for node in fn.nodes["subscript_expression"]:
        name = text(field(node, "argument"))
        base = storage.resolve(name)
        if not base or name in local or base[0] in local:
            continue
        expr = field(node, "index")
        cast = (
            expr.type == "cast_expression" and text(field(expr, "type")) == "uint16_t"
        )
        if cast:
            expr = field(expr, "value")
        parts = affine(expr, storage.values, indices, exact)
        if not parts:
            continue
        off, index, stride = parts
        if cast:
            off %= 65536
        block, start = base
        pos = start + off
        if storage.contains(block, pos) and 0 <= off <= 65535 - 255 * stride:
            yield node, (block, pos), index, stride


def located(source, header, blocks, proven=True):
    """The storage of the blocks and every access with a known place in it.

    `proven` reads a byte sum through its conversion where no value wraps."""
    root, funcs = parse(source.replace("CGEN_STORAGE", " " * 12).encode())
    storage = Storage(header, blocks, root)
    ranges = ValueSets(funcs, storage.values) if proven else None
    return storage, [
        site for fn in funcs.values() for site in accesses(fn, storage, ranges)
    ]


def replacements(source, sites, names, aliases, pointers):
    """The text replacing each outermost access, and how many of each kind."""
    edits, stats = {}, Counter(views=len(names))
    for node, key, index, stride in sorted(sites, key=lambda site: len(text(site[0]))):
        if key in names and bool(index) in pointers:
            value = reference(node, names[key], index, stride)
        else:
            value = aliases.use(node, key, index, stride)
            if not value:
                continue
        for (start, end), inner in list(edits.items()):
            if node.start_byte <= start and end <= node.end_byte:
                value = value.replace(" ".join(source[start:end].split()), inner)
                del edits[start, end]
        edits[node.start_byte, node.end_byte] = value
        stats["strided" if stride > 1 else "indexed" if index else "fixed"] += 1
    return [(start, end, value) for (start, end), value in edits.items()], stats


def rewrite(source, header, blocks, mode="both", proven=True):
    """Share one typed pointer per physical byte across reads and writes."""
    if not blocks or "\nCGEN_STORAGE\n" not in source:
        return source, header, {}
    storage, sites = located(source, header, blocks, proven)
    pointers = POINTERS.get(mode, ())
    direct = [site for site in sites if bool(site[2]) in pointers]
    names, defs = declarations(direct, source, header)
    aliases = (Rows if mode == "rows" else Accessors)(
        source, header, names.values(), storage
    )
    edits, stats = replacements(source, sites, names, aliases, pointers)
    result = format_changes(splice(source, edits), source)
    stats["accessors"] = len(aliases.names)
    defs.extend(aliases.definitions())
    if defs:
        result = result.replace(
            "\nCGEN_STORAGE\n", "\nCGEN_STORAGE\n" + "\n".join(defs) + "\n", 1
        )
    return result, header, dict(stats)


def declarations(sites, source, header):
    """Give aliases of one physical element the same C identifier."""
    indexed = {key for _, key, x, _ in sites if x}
    taken = mentioned(source, header)
    names = {}
    defs = []
    for key in sorted({site[1] for site in sites}):
        block, pos = key
        role = "column" if key in indexed else "state"
        name = unique(f"{role}_{block.lower()}_{pos:02x}", taken)
        names[key] = name
        defs.append(f"static uint8_t *const {name} = &{block}[{pos:#x}];")
    return names, defs


def scaled(index, stride):
    """Spell an index multiplied by its stride."""
    if stride == 1:
        return index
    return f"{index} * {stride}" if index.isidentifier() else f"({index}) * {stride}"


def reference(node, name, index, stride):
    """Preserve postfix precedence for scalar lvalues."""
    if index:
        return f"{name}[{scaled(index, stride)}]"
    if node.parent.type in ("update_expression", "subscript_expression"):
        return f"(*{name})"
    return "*" + name


class Accessors:
    """Retain original index conversions and addressing for sensitive codegen."""

    def __init__(self, source, header, reserved, storage):
        self.taken = mentioned(source, header) | set(reserved)
        self.storage = storage
        self.names = {}
        self.defs = []

    def definitions(self):
        """Every macro the accessors expand to."""
        return self.defs

    def declare(self, key, stride, expr):
        """Group equal expressions modulo the byte index."""
        block, pos = key
        role = "column" if stride else "state"
        name = unique(f"{role}_{block.lower()}_{pos:02x}", self.taken)
        params = "(idx)" if stride else ""
        self.defs.append(f"#define {name}{params} {expr}")
        self.names[key, stride] = name

    def use(self, node, key, index, stride):
        """Avoid replacing already named direct array reads."""
        expr = " ".join(text(node).split())
        if index:
            if text(field(node, "index")) == index:
                return None
            place = next(n for n in walk(node) if " ".join(text(n).split()) == index)
            edit = place.start_byte, place.end_byte, "(idx)"
            expr = " ".join(splice(text(node), [edit], node.start_byte).split())
        if (key, stride) not in self.names:
            self.declare(key, stride, expr)
        return self.names[key, stride] + (f"({index})" if index else "")


class Rows(Accessors):
    """Read each indexed byte as a member of the record its index selects.

    The record of an array starts at the array plus the index, and its
    members lie at the constant displacements: the address is the array,
    plus the index, plus the displacement."""

    def __init__(self, source, header, reserved, storage):
        super().__init__(source, header, reserved, storage)
        self.members = defaultdict(dict)

    def use(self, node, key, index, stride):
        """Name the member at this displacement from the subscripted array."""
        if not index:
            return None
        block, pos = key
        array = text(field(node, "argument"))
        start = self.storage.resolve(array)[1]
        base, offset = (array, pos - start) if pos >= start else (block, pos)
        members = self.members[base]
        if offset not in members:
            members[offset] = unique(f"column_{block.lower()}_{pos:02x}", self.taken)
            self.names[key, base] = members[offset]
        return f"{members[offset]}({scaled(index, stride)})"

    def definitions(self):
        """Declare one record per array, then the accessor of each member."""
        defs = []
        for base, members in self.members.items():
            row = unique(f"{base.lower()}_row", self.taken)
            fields, end = [], 0
            for offset, name in sorted(members.items()):
                if offset > end:
                    fields.append(f"uint8_t {row}_pad_{end:02x}[{offset - end}];")
                fields.append(f"uint8_t {name};")
                end = offset + 1
            defs.append(
                f"struct __attribute__((may_alias)) {row} {{ {' '.join(fields)} }};"
            )
            defs.append(f"#define {row}(idx) ((struct {row} *)({base} + (idx)))")
            defs.extend(
                f"#define {name}(idx) ({row}(idx)->{name})" for name in members.values()
            )
        return defs
