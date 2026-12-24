"""Recover fixed and indexed byte views of shared generated storage."""

import re
from collections import Counter
from recovery.index_flow import operator
from recovery.layout_types import DEFINE, NUMBER, pointer, binding
from recovery.layout_rewrite import unique, format_changes
from recovery.share_records import splice
from recovery.traversal import parse, field, text


def number(value, constants):
    """Resolve integer literals and simple macro aliases."""
    if re.fullmatch(NUMBER, value) and not re.match(r"0[0-9]", value):
        return int(value, 0)
    return constants.get(value)


class Storage:
    """Map byte views to offsets in their original backing array."""

    def __init__(self, header, blocks):
        self.defs = dict(DEFINE.findall(header))
        self.values = {}
        for name, value in self.defs.items():
            val = number(value.strip(), self.values)
            if val is not None:
                self.values[name] = val
        self.blocks = {
            b: self.values[b + "_LEN"]
            for b in blocks
            if b + "_LEN" in self.values
            and re.search(r"\buint8_t\s+" + b + r"\[" + b + r"_LEN\]", header)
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
            if not spec or spec[3]:
                break
            name, delta, label, _ = spec
            if delta is not None:
                offset += int(delta, 0)
            elif label + "_ORG" in self.values and name + "_ORG" in self.values:
                offset += self.values[label + "_ORG"] - self.values[name + "_ORG"]
            else:
                break
        return None


def affine(node, constants, indices):
    """Return displacement, byte index and stride for a single positive term."""
    if node.type == "parenthesized_expression":
        return affine(node.named_children[0], constants, indices)
    name = text(node)
    if name in indices:
        return 0, name, 1
    val = number(name, constants)
    if val is not None:
        return val, None, 0
    if node.type != "binary_expression":
        return None
    left = affine(field(node, "left"), constants, indices)
    right = affine(field(node, "right"), constants, indices)
    if not left or not right or (left[1] and right[1]):
        return None
    return combine(operator(node), left, right)


def combine(op, left, right):
    """Compose one unsigned byte term with a constant."""
    a, x, s = left
    b, y, t = right
    if op == "+":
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


def accesses(fn, storage):
    """Only remove a narrowing cast if the entire indexed range fits."""
    indices = {
        key
        for key, decls in fn.bindings.items()
        if len(decls) == 1 and text(field(decls[0], "type")) == "uint8_t"
    }
    local = {
        binding(n)
        for kind in ("declaration", "parameter_declaration")
        for decl in fn.nodes[kind]
        for n in decl.children_by_field_name("declarator")
    }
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
        parts = affine(expr, storage.values, indices)
        if not parts:
            continue
        off, index, stride = parts
        if cast:
            off %= 65536
        block, start = base
        pos = start + off
        if storage.contains(block, pos) and 0 <= off <= 65535 - 255 * stride:
            yield node, (block, pos), index, stride


def rewrite(source, header, blocks, mode="both"):
    """Share one typed pointer per physical byte across reads and writes."""
    if not blocks or "\nCGEN_STORAGE\n" not in source:
        return source, header, {}
    storage = Storage(header, blocks)
    funcs = parse(source.replace("CGEN_STORAGE", " " * 12).encode())[1]
    sites = [site for fn in funcs.values() for site in accesses(fn, storage)]
    direct = [
        site for site in sites if mode in ("both", "indexed" if site[2] else "fixed")
    ]
    names, defs = declarations(direct, source, header)
    aliases = Accessors(source, header, names.values())
    edits = []
    stats = Counter(views=len(names))
    for node, key, index, stride in sites:
        if key in names:
            value = reference(node, names[key], index, stride)
        else:
            value = aliases.use(node, key, index, stride)
            if not value:
                continue
        edits.append((node.start_byte, node.end_byte, value))
        stats["strided" if stride > 1 else "indexed" if index else "fixed"] += 1
    result = format_changes(splice(source, edits), source)
    stats["accessors"] = len(aliases.defs)
    defs.extend(aliases.defs)
    if defs:
        result = result.replace(
            "\nCGEN_STORAGE\n", "\nCGEN_STORAGE\n" + "\n".join(defs) + "\n", 1
        )
    return result, header, dict(stats)


def declarations(sites, source, header):
    """Give aliases of one physical element the same C identifier."""
    indexed = {key for _, key, x, _ in sites if x}
    taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
    names = {}
    defs = []
    for key in sorted({site[1] for site in sites}):
        block, pos = key
        role = "column" if key in indexed else "state"
        name = unique(f"{role}_{block.lower()}_{pos:02x}", taken)
        names[key] = name
        defs.append(f"static uint8_t *const {name} = &{block}[{pos:#x}];")
    return names, defs


def reference(node, name, index, stride):
    """Preserve postfix precedence for scalar lvalues."""
    if index:
        suffix = f" * {stride}" if stride > 1 else ""
        return f"{name}[{index}{suffix}]"
    if node.parent.type in ("update_expression", "subscript_expression"):
        return f"(*{name})"
    return "*" + name


class Accessors:
    """Retain original index conversions and addressing for sensitive codegen."""

    def __init__(self, source, header, reserved):
        self.taken = set(re.findall(r"\b\w+\b", source + "\n" + header)).union(reserved)
        self.names = {}
        self.defs = []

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
            expr = re.sub(r"\b" + index + r"\b", "(idx)", expr)
        if (key, stride) not in self.names:
            self.declare(key, stride, expr)
        return self.names[key, stride] + (f"({index})" if index else "")
