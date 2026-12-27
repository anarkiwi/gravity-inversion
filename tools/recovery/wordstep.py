# SPDX-License-Identifier: Apache-2.0
# Adapted from anarkiwi/wayward-eagle (Josh Bailey) for the recovery pipeline.
"""Render proven split-word advances, preserving conditional high-byte stores."""

from collections import Counter, defaultdict

from pycparser import c_ast as c

from csyntax import names
from wayward_eagle.c import query as q, text
from wayward_eagle.cursors import _constant

_HELPER = b"""static inline unsigned char
cursor_advance(unsigned char *cursor_bytes, unsigned short cursor_stride) {
    unsigned short cursor_next = cursor_bytes[0] | ((unsigned short)cursor_bytes[1] << 8);
    cursor_next += cursor_stride;
    cursor_bytes[0] = cursor_next;
    cursor_bytes[1] = cursor_next >> 8;
    return cursor_next >> 8;
}

"""


#: The names the helper uses.
OWN = {"cursor_advance", "cursor_bytes", "cursor_stride", "cursor_next"}


def _slot(front, node):
    if not (
        isinstance(node, c.ArrayRef)
        and isinstance(node.name, c.ID)
        and isinstance(node.subscript, c.Constant)
        and front.sema[node].type.canon == "unsigned char"
    ):
        return None
    size = front.sema[node.name].type.canon.partition("[")[2].removesuffix("]")
    index = _constant(node.subscript)
    if size.isdecimal() and index is not None and 0 <= index < int(size):
        return front.sema[node.name].ref, index
    return None


def _byte(front, decl):
    return (
        isinstance(decl, c.Decl)
        and not decl.storage
        and not decl.quals
        and not front.symbol(decl).attrs
        and front.sema[decl].type.canon == "unsigned char"
    )


def _ref(front, node, decl):
    return isinstance(node, c.ID) and front.sema[node].ref == front.sema[decl].ref


def _sum(expr):
    return isinstance(expr, c.BinaryOp) and expr.op == "+"


def _threshold(front, expr, decl, slot, width):
    if not isinstance(expr, c.BinaryOp):
        return False
    bounds = {">": 255 - width, ">=": 256 - width}
    if width == 1:
        bounds["=="] = 255
    return (
        expr.op in bounds
        and _constant(expr.right) == bounds[expr.op]
        and (_ref(front, expr.left, decl) if decl else _slot(front, expr.left) == slot)
    )


def _saved(front, row, parts, slot):
    decl, low, update, *rest = parts
    if not _threshold(front, decl.init, None, slot, row["stride"]):
        return None
    prefix = ""
    if _byte(front, update) and rest:
        high = rest[0]
        expr = update.init
        if not isinstance(high, c.Assignment) or not _ref(front, high.rvalue, update):
            return None
        prefix = f"{front.sema[update].type.qual} {update.name} = "
    elif isinstance(update, c.Assignment):
        high = update
        expr = high.rvalue
    else:
        return None
    upper = (slot[0], slot[1] + 1)
    if not (
        _sum(expr)
        and _slot(front, expr.left) == upper
        and _ref(front, expr.right, decl)
    ):
        return None
    if (
        high.op == "="
        and _slot(front, high.lvalue) == upper
        and text(high.lvalue) == row["high"]
        and front.line(high) == row["evidence"]["stores"][-1]
    ):
        return high, f"{prefix}cursor_advance(&{text(low.lvalue)}, {row['stride']})"
    return None


def _conditional(front, row, parts, slot):
    decl, low, guard = parts[:3]
    if (
        row["stride"] == 1
        and isinstance(guard, c.If)
        and _slot(front, decl.init) == slot
        and _threshold(front, guard.cond, decl, None, 1)
        and front.text[
            front.range(guard)[0].offset : front.range(guard.cond)[0].offset
        ].split(None)
        in ([b"if", b"("], [b"if("])
    ):
        start = front.range(guard)[0].offset
        indent = front.text[front.text.rfind(b"\n", 0, start) + 1 : start].decode()
        if not indent.strip():
            cell = text(low.lvalue)
            return guard.cond, f"++{cell};\n{indent}if ({cell} == 0"
    return None


def _match(front, row, parts, uses):
    decl, low = parts[:2]
    slot = _slot(front, low.lvalue)
    saved = row["evidence"]["kind"] == "saved-carry"
    if not (
        slot
        and _byte(front, decl)
        and uses[front.sema[decl].ref] == (1 if saved else 2)
        and low.op == "="
        and _sum(low.rvalue)
        and _constant(low.rvalue.right) == row["stride"]
        and (
            _slot(front, low.rvalue.left) == slot
            if saved
            else _ref(front, low.rvalue.left, decl)
        )
    ):
        return None
    return (_saved if saved else _conditional)(front, row, parts, slot)


def _span(front, start, end, replacement):
    if front.source(start) is None or front.source(end) is None:
        return
    begin = front.range(start)[0].offset
    last = front.range(end)[1]
    finish = last.offset + last.toklen
    if not set(b"/,#\\").intersection(front.text[begin:finish]):
        yield begin, finish, replacement.encode()


def _windows(front, func, candidates):
    nodes = list(q.walk(func.body))
    uses = Counter(
        front.sema[n].ref for n in nodes if isinstance(n, c.ID) and n in front.sema
    )
    for block in nodes:
        if not isinstance(block, c.Compound):
            continue
        items = block.block_items or []
        for i in range(1, len(items) - 1):
            low = items[i]
            if not isinstance(low, c.Assignment):
                continue
            row = candidates.get((front.line(low), front.source(low.lvalue)))
            if row and (match := _match(front, row, items[i - 1 : i + 3], uses)):
                yield from _span(front, items[i - 1], *match)


def edits(unit, rows):
    """Yield source byte edits for contiguous, unaliased cursor updates."""
    front = unit.c
    candidates = defaultdict(dict)
    enabled = not names(front.text) & OWN
    for row in rows:
        if row["kind"] != "word":
            continue
        kind = row["evidence"].get("kind")
        if kind == "conditional-carry" or (enabled and kind == "saved-carry"):
            candidates[row["function"]][row["line"], row["cell"]] = row
    inserted = False
    for func in unit.functions:
        if func.decl.name in candidates and front.source(func) is not None:
            for edit in _windows(front, func, candidates[func.decl.name]):
                if not inserted and b"cursor_advance(" in edit[2]:
                    offset = front.range(func)[0].offset
                    yield offset, offset, _HELPER
                    inserted = True
                yield edit
