"""16-bit arithmetic generated C still does in bytes, the `wordmath` metric
(docs/readability.md, *Word arithmetic*)."""

import argparse
from collections import Counter
import json
import pathlib
import sys

from tree_sitter import Query, QueryCursor

from sidlifter import csyntax
from sidlifter.csyntax import field, text
from sidlifter.constructs import ROOT

OUT = ROOT / "out" / "readability"
#: The byte operations a word takes: a truth value added or subtracted, two bytes made a word,
#: and a word's high byte taken.
CLASSES = ("carry", "join", "split")
FUNCTIONS = Query(csyntax.C, "(function_definition) @function")
BINARIES = Query(csyntax.C, "(binary_expression) @operation")
WRITES = Query(
    csyntax.C,
    "[(init_declarator declarator: (identifier) @name value: (_) @value)"
    ' (assignment_expression left: (identifier) @name operator: "=" right: (_) @value)]',
)
CHANGES = Query(
    csyntax.C,
    "[(parameter_declaration declarator: (identifier) @name)"
    " (update_expression argument: (identifier) @name)"
    " (assignment_expression left: (identifier) @name operator: _ @operator)]",
)
ADDITIONS = Query(
    csyntax.C,
    '[(binary_expression left: (_) @term operator: ["+" "-"] right: (_) @term)'
    ' (assignment_expression operator: ["+=" "-="] right: (_) @term)]',
)
TRUTHS = frozenset(("<", "<=", ">", ">=", "==", "!=", "&&", "||"))


def bare(node):
    """``node`` out of its parentheses and casts."""
    while node.type in ("parenthesized_expression", "cast_expression"):
        node = field(node, "value") or node.named_children[-1]
    return node


def operation(node):
    """``(operator, left, right)`` of a bare binary expression, else Nones."""
    node = bare(node)
    if node.type != "binary_expression":
        return None, None, None
    return text(field(node, "operator")), field(node, "left"), field(node, "right")


def by_byte(node, operator):
    """Whether ``node`` shifts by a byte's bits with ``operator``."""
    op, _, bits = operation(node)
    return op == operator and csyntax.integer(text(bare(bits))) == 8


def is_truth(node, names=frozenset()):
    """Whether ``node`` is a comparison, a logical operation or one of ``names``."""
    node = bare(node)
    if node.type == "unary_expression":
        return text(field(node, "operator")) == "!"
    return operation(node)[0] in TRUTHS or text(node) in names


def flags(function):
    """The locals of ``function`` that only ever hold truth values, one at least computed."""
    written, changed = {}, set()
    for _, at in QueryCursor(WRITES).matches(function):
        written.setdefault(text(at["name"][0]), []).append(bare(at["value"][0]))
    for _, at in QueryCursor(CHANGES).matches(function):
        if "operator" not in at or text(at["operator"][0]) != "=":
            changed.add(text(at["name"][0]))
    return {
        name
        for name, values in written.items()
        if name not in changed
        and any(map(is_truth, values))
        and all(is_truth(v) or text(v) in ("0", "1") for v in values)
    }


def count(code):
    """``{class: sites}`` of :data:`CLASSES` in C text."""
    found = Counter(dict.fromkeys(CLASSES, 0))
    root = csyntax.PARSER.parse(code.encode()).root_node
    for function in QueryCursor(FUNCTIONS).captures(root).get("function", ()):
        held = flags(function)
        terms = QueryCursor(ADDITIONS).captures(function).get("term", ())
        found["carry"] += sum(is_truth(term, held) for term in terms)
        for node in QueryCursor(BINARIES).captures(function).get("operation", ()):
            op, left, right = operation(node)
            found["split"] += by_byte(node, ">>")
            found["join"] += op in ("|", "+") and (
                by_byte(left, "<<") or by_byte(right, "<<")
            )
    return dict(found)


def main(argv=None):
    """CLI entry point: print {<name>:<class>: sites} of each generated file as JSON."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    args = ap.parse_args(argv)
    paths = sorted(args.out.glob("*.c"))
    if not paths:
        print(f"{args.out}: no C (make discovery)", file=sys.stderr)
        return 1
    got = {
        f"{path.stem}:{name}": n
        for path in paths
        for name, n in count(path.read_text(encoding="utf-8")).items()
    }
    print(json.dumps(got, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
