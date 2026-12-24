"""Read bytes addressed through a pointer as members of a typed record."""

import re
from collections import defaultdict

from recovery.index_flow import operator
from recovery.indirect import record, translation_unit
from recovery.layout_rewrite import format_changes, unique
from recovery.share_records import splice
from recovery.traversal import arguments, field, text
from recovery.typed_views import Storage, number, operands

ACCESSOR = re.compile(
    r"^#define (\w+)\(addr, off\) (?:CGEN_IX\((\w+), \(addr\) - \2_ORG, \(off\)\)"
    r"|(\w+)\[\(uint16_t\)\(\(addr\) \+ \(off\) - \3_ORG\)\])$",
    re.M,
)
READER = re.compile(
    r"^#define (\w+)\(addr\) (\w+)\[\(uint16_t\)\(\(addr\) - \2_ORG\)\]$", re.M
)
CELL = re.compile(
    r"^#define (\w+)\(block, addr\) block\[\(addr\) - block##_ORG\]$", re.M
)


def terms(node, sign=1, top=True):
    """Flatten a 16-bit address sum into signed terms."""
    wide = node.type == "cast_expression" and text(field(node, "type")) == "uint16_t"
    if node.type == "parenthesized_expression" or (wide and not top):
        yield from terms(node.named_children[-1], sign, False)
    elif node.type == "binary_expression" and operator(node) in ("+", "-"):
        yield from terms(field(node, "left"), sign, False)
        right = sign if operator(node) == "+" else -sign
        yield from terms(field(node, "right"), right, False)
    else:
        yield sign, node


def word(node, fn, pointers):
    """Whether an operand is a 16-bit address: a word local, a cursor
    accessor, or a low byte joined with a shifted high byte."""
    while node.type == "parenthesized_expression":
        node = node.named_children[0]
    if node.type == "identifier":
        decls = fn.bindings.get(text(node), ())
        return len(decls) == 1 and text(field(decls[0], "type")) == "uint16_t"
    if node.type == "call_expression":
        return text(field(node, "function")) in pointers
    return (
        node.type == "binary_expression"
        and operator(node) == "|"
        and "<<" in text(node)
    )


class Found:  # pylint: disable=too-few-public-methods
    """What the accesses seen so far need declared, per array."""

    def __init__(self):
        self.fields = defaultdict(dict)
        self.indexed, self.names = {}, {}
        self.sites = defaultdict(int)


class Records:
    """Collect the record of each array and the members its accesses name."""

    def __init__(self, source, header, earlier=None):
        root, self.funcs = translation_unit(source)
        blocks = set(re.findall(r"\buint8_t\s+(\w+)\[\1_LEN\]", header))
        self.storage = Storage(header, blocks, root)
        self.accessors = {m[1]: m[2] or m[3] for m in ACCESSOR.finditer(header)}
        self.cells = set(CELL.findall(header))
        self.pointers = set(re.findall(r"^#define (\w+)\(\) ", header, re.M))
        self.taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
        self.found = earlier.found if earlier else Found()
        for names in (self.indexed, self.names, *self.fields.values()):
            self.taken.update(names.values())

    fields = property(lambda self: self.found.fields)
    indexed = property(lambda self: self.found.indexed)
    sites = property(lambda self: self.found.sites)
    names = property(lambda self: self.found.names)

    def subscript(self, fn, node):
        """Split a wrapped subscript into its array, address and displacement."""
        array, index = text(field(node, "argument")), field(node, "index")
        if index.type != "cast_expression" or text(field(index, "type")) != "uint16_t":
            return None
        byte = operands(fn, self.storage, set())
        address, offset, rest, origins = [], 0, [], 0
        for sign, term in terms(field(index, "value")):
            value = number(text(term), self.storage.values)
            if sign < 0 and text(term) == array + "_ORG":
                origins += 1
            elif value is not None:
                offset += sign * value
            elif sign > 0 and word(term, fn, self.pointers):
                address.append(text(term))
            elif sign > 0 and byte(term):
                rest.append(text(term))
            else:
                return None
        if origins != 1 or len(address) != 1 or offset < 0:
            return None
        if not rest:
            return array, address[0], str(offset)
        return array, address[0], " + ".join(rest + [str(offset)] * bool(offset))

    def match(self, fn, node):
        """The array, address and displacement of one record access."""
        if node.type == "subscript_expression":
            return self.subscript(fn, node)
        name = text(field(node, "function"))
        if name in self.accessors and len(arguments(node)) == 2:
            address, offset = map(text, arguments(node))
            fixed = number(offset, {}) is not None
            return (self.accessors[name], address, offset) if fixed else None
        if name in self.cells and len(arguments(node)) == 2:
            return *map(text, arguments(node)), "0"
        found = record(node)
        return found and (found[0], text(found[1]), text(found[2]))

    def bytes(self, array):
        """The member holding a record's bytes for a computed displacement."""
        if array not in self.indexed:
            self.indexed[array] = unique("bytes", self.taken)
        return self.indexed[array]

    def member(self, array, offset):
        """Spell the member at a constant displacement, or the indexed bytes."""
        value = number(offset, {})
        if value is None:
            return f"{self.bytes(array)}[{offset}]"
        fields = self.fields[array]
        if value not in fields:
            fields[value] = unique(f"field{value}", self.taken)
        return fields[value]

    def pointer(self, array):
        """The accessor of the record an address selects in one array."""
        if array not in self.names:
            self.names[array] = unique(f"{array.lower()}_at", self.taken)
        return self.names[array]

    def macros(self, header):
        """Yield each accessor macro with a body reading a member of its record."""
        for name, array in READER.findall(header):
            if self.storage.resolve(array):
                member = self.fields[array].setdefault(
                    0, unique(name.removeprefix("read_"), self.taken)
                )
                yield name, f"(addr) ({self.pointer(array)}(addr)->{member})"
        for name, array in self.accessors.items():
            if self.storage.resolve(array):
                body = f"{self.pointer(array)}(addr)->{self.bytes(array)}[off]"
                yield name, f"(addr, off) ({body})"

    def edits(self):
        """Replace each outermost access by a member of its record."""
        for fn in self.funcs.values():
            end = 0
            nodes = fn.nodes["call_expression"] + fn.nodes["subscript_expression"]
            for node in sorted(nodes, key=lambda n: n.start_byte):
                found = node.start_byte >= end and self.match(fn, node)
                if not found or not self.storage.resolve(found[0]):
                    continue
                array, address, offset = found
                self.sites[array] += 1
                end = node.end_byte
                yield node.start_byte, end, (
                    f"{self.pointer(array)}({address})->{self.member(array, offset)}"
                )

    def definitions(self):
        """Declare each record with its named members over its bytes."""
        for array, pointer in self.names.items():
            block, start = self.storage.resolve(array)
            tag = unique(f"{array.lower()}_record", self.taken)
            members, end = [], 0
            for offset, name in sorted(self.fields[array].items()):
                if offset > end:
                    members.append(f"uint8_t {tag}_pad_{end}[{offset - end}];")
                members.append(f"uint8_t {name};")
                end = offset + 1
            parts = [f"struct {{ {' '.join(members)} }};"] * bool(members)
            if array in self.indexed:
                extent = self.storage.blocks[block] - start
                parts.append(f"uint8_t {self.indexed[array]}[{extent}];")
            yield f"union __attribute__((may_alias)) {tag} {{ {' '.join(parts)} }};"
            yield (
                f"#define {pointer}(addr) "
                f"((union {tag} *)({array} + (uint16_t)((addr) - {array}_ORG)))"
            )


def rewrite(source, header):
    """Type the records of every block, innermost accesses last.

    Accesses in function bodies name their member; the accessor macros of
    the header read the same records, for the uses that stay calls."""
    if "\nCGEN_STORAGE\n" not in source:
        return source, header, {"sites": {}}
    original, records = source, Records(source, header)
    macros = dict(records.macros(header))
    while True:
        edits = list(records.edits())
        if not edits:
            break
        source = splice(source, edits)
        records = Records(source, header, records)
    if not records.names:
        return source, header, {"sites": {}}
    header = re.sub(
        r"^#define (\w+)\([^)\n]*\) [^\n]*$",
        lambda found: (
            f"#define {found[1]}{macros[found[1]]}" if found[1] in macros else found[0]
        ),
        header,
        flags=re.M,
    )
    source = format_changes(source, original).replace(
        "\nCGEN_STORAGE\n",
        "\nCGEN_STORAGE\n" + "\n".join(records.definitions()) + "\n",
        1,
    )
    return source, header, {"sites": dict(records.sites), "macros": sorted(macros)}
