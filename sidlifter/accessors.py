"""A lift's C with its header's accessors as single typed accesses, or spelled out in bytes
(docs/readability.md, *Accessors*)."""

from bisect import bisect_right
from contextlib import contextmanager
import json
import pathlib
from tempfile import TemporaryDirectory

from sidlifter import archive_access as lookaside

from sidlifter import csyntax

#: The one access each accessor is, its operands evaluated once: a word is reached from its low
#: byte's element and the distance to its high byte.
TYPED = {
    lookaside.READ: "#define word(w, i) (*word_of(&w##_lo[i], w##_hi - w##_lo))",
    lookaside.WRITE: "#define word_set(w, i, x) "
    "(*word_of(&w##_lo[i], w##_hi - w##_lo) = (x))",
    lookaside.NEXT: "#define word_at(a, i) (*word_of(&(a)[i], 1))",
    lookaside.DATA: "#define data_at(o, a) (o[(a) - o##_ORG])",
    lookaside.ROW: "#define row_at(o, a) ((const struct o##_row *)&o[(a) - o##_ORG])",
}
DECLARED = """#include <stddef.h>
uint16_t *word_of(const uint8_t *low, ptrdiff_t high) __attribute__((const));
"""


def _directives(text):
    """Text as its logical lines free of spacing, each between newlines."""
    lines = text.replace("\\\n", " ").splitlines()
    return "\n" + "".join("".join(line.split()) + "\n" for line in lines)


def defined(header):
    """The accessors header text defines in the lifter's own words, however laid out: a macro of
    another body, or defined again elsewhere, is none."""
    held = _directives(header)
    names = []
    for name, text in lookaside.MACROS.items():
        before, own, after = held.partition(_directives(text))
        if name in TYPED and own and f"#define{name}(" not in before + after:
            names.append(name)
    return names


def typed(header):
    """Header text with each accessor it defines (:func:`defined`) as its one typed access; any
    other macro keeps its expansion."""
    names = defined(header)
    if not names:
        return header
    forms = (f"#undef {name}\n{TYPED[name]}\n" for name in names)
    return "".join((header, DECLARED, *forms))


def _copy(path, out, text, view=str):
    """The path of C ``text`` written to ``out`` under the name of ``path``, beside the headers
    it includes from there as ``view`` gives them."""
    out.mkdir(parents=True, exist_ok=True)
    (out / path.name).write_text(text, encoding="utf-8")
    for name in csyntax.includes(text):
        if (header := path.with_name(name)).is_file():
            shown = view(header.read_text(encoding="utf-8"))
            (out / name).write_text(shown, encoding="utf-8")
    return out / path.name


def copy_typed(path, out):
    """A copy of C file ``path`` in directory ``out`` with its accessors :func:`typed`."""
    path = pathlib.Path(path)
    return _copy(path, pathlib.Path(out), path.read_text(encoding="utf-8"), typed)


def copy_bytes(path, out, info):
    """A copy of C file ``path`` in directory ``out`` with its accessors :func:`bytewise`."""
    path = pathlib.Path(path)
    text = bytewise(path.read_text(encoding="utf-8"), info)
    return _copy(path, pathlib.Path(out), text)


@contextmanager
def counted(paths):
    """Copies of C files ``paths`` as a readability metric counts them (:func:`copy_typed`)."""
    with TemporaryDirectory() as out:
        yield [copy_typed(path, out) for path in paths]


def bytewise(c, info):
    """The text of a lift's ``c`` with every accessor spelled out in bytes, line for line; as it
    is where ``info`` lists no words, that of a lifter without accessors."""
    return lookaside.bytewise(c, info) if info and "words" in info else c


def _tagged(c, info):
    """:func:`bytewise` of ``c`` with ``__<n>`` after each name it takes from ``c``, and the
    ``(line, column)`` in ``c`` of each ``n``."""
    tagged, last, words, rows, origin = [], 0, {}, {}, []
    starts, accessor = csyntax.line_starts(c), None
    for start, name in csyntax.tokens(c):
        if name in lookaside.MACROS:
            accessor = start
            continue
        if c[last:start].rstrip().endswith("->"):
            continue
        tag = f"__{len(origin)}"
        at = start if accessor is None else accessor
        line = bisect_right(starts, at)
        origin.append((line, at - starts[line - 1] + 1))
        if halves := info["words"].get(name):
            words[name + tag] = [half + tag for half in halves]
        if row := info.get("rows", {}).get(name):
            rows[name + tag] = row | {"array": row["array"] + tag}
        tagged += c[last : start + len(name)], tag
        last, accessor = start + len(name), None
    text = "".join((*tagged, c[last:]))
    return bytewise(text, info | {"words": words, "rows": rows}), origin


def places(c, info):
    """``{(line, column, name) in bytewise(c, info): (line, column) in c}`` of each name ``c``
    spells there but fields, the array of an accessor or a row at that accessor."""
    if not info or "words" not in info:
        return {}
    text, origin = _tagged(c, info)
    starts, out, before = csyntax.line_starts(text), {}, (0, 0)
    for start, name in csyntax.tokens(text):
        plain, _, rest = name.partition("__")
        number = rest.partition("_")[0]
        line = bisect_right(starts, start)
        cut = before[1] if before[0] == line else 0
        if plain and number.isdecimal():
            name = plain + rest.removeprefix(number)
            out[line, start - starts[line - 1] + 1 - cut, name] = origin[int(number)]
            cut += len("__" + number)
        before = line, cut
    return out


def state(info):
    """The names of a lift's state arrays, None where ``info`` lists no arrays."""
    if info and "memory" in info:
        return set(info["memory"]).difference(info.get("state", {}).get("vars", {}))
    if not info or "objects" not in info:
        return None
    names = {name for name, at in info["objects"].items() if at["state"]}
    names.update(
        cell.partition("[")[0] for cell in info.get("state", {}).get("vars", {})
    )
    return names


def beside(path):
    """The info.json beside the lift at ``path``, None without."""
    try:
        return json.loads(path.with_name("info.json").read_bytes())
    except FileNotFoundError:
        return None
