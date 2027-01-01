"""Expand the accessor spellings of archived generated C for source metrics."""

import string
from pycparser.c_lexer import CLexer

READ, WRITE, NEXT, DATA, ROW = "word", "word_set", "word_at", "data_at", "row_at"
HALVES = ("_lo", "_hi")
MACROS = {
    READ: "#define word(w, i) ((uint16_t)((uint16_t)w##_hi[i] << 8 | w##_lo[i]))",
    WRITE: "#define word_set(w, i, x) \\\n"
    "  do { uint16_t w##_x = (x); w##_lo[i] = (uint8_t)w##_x; \\\n"
    "    w##_hi[i] = (uint8_t)(w##_x >> 8); } while (0)",
    # With 16-bit pointers one load, which the compiler adds to as a word.
    NEXT: """#if UINTPTR_MAX == 0xFFFF
typedef uint16_t __attribute__((may_alias, aligned(1))) cgen_word;
#define word_at(a, i) (*(const cgen_word *)((a) + (i)))
#else
#define word_at(a, i) ((uint16_t)((a)[i] | (a)[(i) + 1] << 8))
#endif""",
    DATA: "#define data_at(o, a) (o[(uint16_t)((a) - o##_ORG)])",
    ROW: "#define row_at(o, a) \\\n"
    "  ((const struct o##_row *)((uintptr_t)(o) - o##_ORG + (uint16_t)(a)))",
}


def spelled(name, low, high, index, value=None):
    """What accessor ``name`` of the word in arrays ``low`` and ``high`` stands for, in bytes."""
    if name == READ:
        return f"(((uint16_t){high}[{index}] << 8) | {low}[{index}])"
    if name == NEXT:
        return f"(((uint16_t){high}[({index}) + 1] << 8) | {low}[{index}])"
    if name == DATA:
        return f"{low}[(uint16_t)(({index}) - {low}_ORG)]"
    if not value.isidentifier():
        stem, tag, suffix = low.partition("__")
        local = stem.removesuffix("_lo") + "_x" + tag + suffix
        return (
            f"{{ uint16_t {local} = ({value}); {low}[{index}] = {local}; "
            f"{high}[{index}] = {local} >> 8; }}"
        )
    return f"{low}[{index}] = {value}; {high}[{index}] = {value} >> 8"


def _field(text, at):
    """``(offset, end)`` of the ``->f1A`` that follows ``at``, else None."""
    for mark in ("->", "f"):
        while text[at : at + 1].isspace():
            at += 1
        if not text.startswith(mark, at):
            return None
        at += len(mark)
    end = at
    while text[end : end + 1] and text[end] in string.digits + "ABCDEF":
        end += 1
    return (int(text[at:end], 16), end) if end - at > 1 else None


def bytewise(text, info):
    """Expand nested archived accessors without moving subsequent lines."""
    out, last, rows = [], 0, info.get("rows", {})
    for start, end, name, args in _calls(text, MACROS.keys() | rows.keys()):
        rest = [bytewise(arg, info) for arg in args[name not in rows :]]
        if name in rows or name == ROW:
            part = _field(text, end)
            if not part:
                raise ValueError(f"row {name} without a byte field")
            offset, end = part
            offset += rows[name]["offset"] if name in rows else 0
            rest = [f"{offset} + ({x})" if offset else x for x in rest]
        if name in rows:
            made = f"{rows[name]['array']}[{rest[0]}]"
        else:
            pair = info["words"].get(args[0], args[:1] * 2)
            made = spelled(DATA if name == ROW else name, *pair, *rest)
        lines = text.count("\n", start, end) - made.count("\n")
        out += text[last:start], made, "\n" * lines
        last = end
    return "".join(out) + text[last:]


def _calls(text, names):
    """``[(start, end, name, arguments)]`` of the calls in C ``text`` of ``names``, outermost
    ones, in order; directives are skipped, and the C printed has no comments."""
    lines = text.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    code = "".join(
        " " * (len(x) - 1) + "\n" if x.lstrip().startswith("#") else x for x in lines
    )
    lexer = CLexer(lambda *_: None)
    lexer.input(code)
    calls, name, start, depth, cuts = [], None, 0, 0, []
    while token := lexer.token():
        at = starts[token.lineno - 1] + token.column - 1
        if name and depth == 0 and token.type != "LPAREN":
            name = None
        if name is None:
            if token.value in names:
                name, start = token.value, at
        elif token.type == "LPAREN":
            depth += 1
            cuts += [at] * (depth == 1)
        elif token.type == "COMMA" and depth == 1:
            cuts.append(at)
        elif token.type == "RPAREN":
            depth -= 1
            if depth == 0:
                args = [text[a + 1 : b].strip() for a, b in zip(cuts, [*cuts[1:], at])]
                calls.append((start, at + 1, name, args))
                name, cuts = None, []
    return calls
