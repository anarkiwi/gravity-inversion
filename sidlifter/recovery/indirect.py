"""Recover byte-pair cursors, origin-relative lvalues and record fields."""

from collections import Counter
from sidlifter.csyntax import addressed, names, numbered, rename
from sidlifter.recovery.index_flow import halves, operator, strip
from sidlifter.recovery.layout_rewrite import unique, extend_header, format_changes
from sidlifter.recovery.share_records import splice
from sidlifter.recovery.spelling import unnumbered
from sidlifter.recovery.traversal import arguments, field, parse, text
from sidlifter.recovery.typed_views import Storage, affine


def translation_unit(source):
    """Keep byte offsets while parsing generated storage and GNU null statements."""
    source = source.replace("CGEN_STORAGE", " " * 12)
    marker = "__attribute__((fallthrough))"
    return parse(source.replace(marker + ";", " " * len(marker) + ";").encode())


def functions(source):
    """Return the generated functions with complete bodies."""
    return translation_unit(source)[1].values()


def relative(node, block):
    """Match an exact subtraction of the corresponding memory origin."""
    if (
        node.type == "binary_expression"
        and operator(node) == "-"
        and text(field(node, "right")) == block + "_ORG"
    ):
        return field(node, "left")
    return None


def fixed(node, values):
    """Identify a single byte cell with a constant displacement."""
    name = text(node)
    if name.startswith("state_") and name in values.defs:
        block, _, place = name.removeprefix("state_").partition("_")
        return block, int(place, 16)
    if node.type != "subscript_expression":
        return None
    block = text(field(node, "argument"))
    if not numbered(block, "R", "C", "B"):
        return None
    expr = field(node, "index")
    if expr.type == "cast_expression" and text(field(expr, "type")) == "uint16_t":
        expr = field(expr, "value")
    parts = affine(expr, values.values, set())
    if parts and 0 <= parts[0] < values.values.get(block + "_LEN", 0):
        return block.lower(), parts[0]
    return None


def cursor(node, values):
    """Recognize a little-endian address assembled from adjacent cells."""
    pair = halves(node)
    if not pair or operator(node) != "|":
        return None
    low, high = (fixed(strip(n), values) for n in pair)
    if not low or high != (low[0], low[1] + 1):
        return None
    body = " ".join(text(node).split())
    known = {k: v for k, v in values.defs.items() if addressed(k, "K")}
    return f"cursor_{low[0]}_{low[1]:02x}", rename(body, known)


def record(node):
    """Keep the original host and target CGEN_IX expansion."""
    if text(field(node, "function")) != "CGEN_IX" or len(arguments(node)) != 3:
        return None
    array, delta, index = arguments(node)
    block = text(array)
    address = relative(delta, block)
    if not address or not block.isidentifier():
        return None
    return block, address, index


def lookup(node):
    """Distinguish an explicitly wrapped sum from plain address subtraction."""
    block = text(field(node, "argument"))
    expr = field(node, "index")
    wrapped = expr.type == "cast_expression" and text(field(expr, "type")) == "uint16_t"
    if wrapped:
        expr = field(expr, "value")
        while expr.type == "parenthesized_expression":
            expr = expr.named_children[0]
    address = relative(expr, block)
    if not address or not block.isidentifier():
        return None
    if wrapped and address.type == "binary_expression" and operator(address) == "+":
        return block, field(address, "left"), field(address, "right")
    if not wrapped and address.type == "identifier":
        return block, address, None
    return None


def cursor_call(node):
    """Whether an address is the call of a cursor accessor."""
    while node.type == "parenthesized_expression":
        node = node.named_children[0]
    return (
        node.type == "call_expression"
        and text(field(node, "function")).startswith("cursor_")
        and not arguments(node)
    )


def candidates(fn):
    """Locate address operands without confusing data arithmetic with pointers."""
    for kind, match in (("call_expression", record), ("subscript_expression", lookup)):
        for node in fn.nodes[kind]:
            spec = match(node)
            if spec:
                yield node, *spec


class Recovery:
    """Intern helpers by expression and avoid capturing generated symbols."""

    def __init__(self, source, header):
        self.taken = names(source, header)
        self.values = Storage(header + "\n" + source, set())
        self.defs = {}
        self.stats = Counter()
        self.locals = {}

    def helper(self, stem, params, body):
        """Reuse a definition only when its expansion agrees."""
        key = params, body
        if key not in self.defs:
            self.defs[key] = unique(stem, self.taken)
        return self.defs[key]

    def pairs(self, source):
        """Limit pointer interpretation to expressions used in addresses."""
        edits = []
        for fn in functions(source):
            for _, _, node, _ in candidates(fn):
                inner = node
                while inner.type == "parenthesized_expression":
                    inner = inner.named_children[0]
                if inner.type != "binary_expression":
                    continue
                info = cursor(inner, self.values)
                if info:
                    stem, body = info
                    name = self.helper(stem, "()", f"({body})")
                    edits.append((node.start_byte, node.end_byte, name + "()"))
                    self.stats["pairs"] += 1
        return splice(source, edits)

    def sites(self, fn):
        """Track addresses only for unambiguous unsigned local bindings."""
        for node, block, address, index in candidates(fn):
            base = text(address)
            if not index and not (
                numbered(base, "v") or unnumbered(base) in ("cell_addr", "record_addr")
            ):
                continue
            decl = fn.bindings.get(base, [])
            local = len(decl) == 1 and text(field(decl[0], "type")) == "uint16_t"
            if not local and not cursor_call(address):
                continue
            yield node, block, base, text(index)

    def render(self, node, block, base, index):
        """Keep offset and origin arithmetic in the same evaluation order."""
        if node.type == "call_expression":
            role = "record"
            body = f"CGEN_IX({block}, (addr) - {block}_ORG, (off))"
        elif index:
            role = "indirect"
            body = f"{block}[(uint16_t)((addr) + (off) - {block}_ORG)]"
        else:
            self.stats["cell"] += 1
            name = self.helper(
                "cell_at", "(block, addr)", "block[(addr) - block##_ORG]"
            )
            return f"{name}({block}, {base})"
        self.stats[role] += 1
        name = self.helper(
            f"{block.lower()}_{role}", "(addr, off)" if index else "(addr)", body
        )
        return f"{name}({base}, {index})" if index else f"{name}({base})"

    def apply(self, source):
        """Rename full local bindings before emitting compact accesses."""
        edits = []
        for fn in functions(source):
            mapping = {}
            taken = self.taken.copy()
            for node, _, base, _ in self.sites(fn):
                if numbered(base, "v") and base not in mapping:
                    stem = (
                        "record_addr" if node.type == "call_expression" else "cell_addr"
                    )
                    mapping[base] = unique(stem, taken)
                    edits.extend(
                        (n.start_byte, n.end_byte, mapping[base]) for n in fn.ids[base]
                    )
            if mapping:
                self.locals[fn.name] = mapping
        source = splice(source, edits)
        edits = []
        for fn in functions(source):
            end = 0
            for node, *args in sorted(self.sites(fn), key=lambda s: s[0].start_byte):
                if node.start_byte >= end:
                    edits.append(
                        (node.start_byte, node.end_byte, self.render(node, *args))
                    )
                    end = node.end_byte
        return splice(source, edits)


def rewrite(source, header):
    """Emit a matching source and header and the local alpha-renaming map."""
    recovery = Recovery(source, header)
    result = recovery.apply(recovery.pairs(source))
    defs = [
        f"#define {name}{params} {body}"
        for (params, body), name in recovery.defs.items()
    ]
    if defs:
        header = extend_header(header, {}, defs)
    return (
        format_changes(result, source),
        header,
        dict(recovery.stats, locals=recovery.locals, helpers=len(defs)),
    )
