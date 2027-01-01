"""Fold adjacent snapshots of proven byte-array views into postincrements."""

from sidlifter.csyntax import defines
from sidlifter.recovery.layout_types import pointer
from sidlifter.recovery.share_records import byte_view
from sidlifter.recovery.traversal import field, offset, text


def _fold(fn, decl, header):
    cell = field(decl, "value")
    lane = text(field(cell, "index"))
    name = text(field(decl, "declarator"))
    statement = decl.parent
    following = statement.next_named_sibling
    if (
        not fn.unique_byte(name)
        or lane not in fn.params
        or not fn.unique_byte(lane)
        or len(statement.named_children) != 2
    ):
        return None
    if (
        not following
        or following.type != "expression_statement"
        or not following.named_children
    ):
        return None
    base = text(field(cell, "argument"))
    view = pointer(defines(header).get(base, ""))
    if not byte_view(view) or view.cast.const:
        return None
    expr = following.named_children[0]
    if (
        expr.type != "assignment_expression"
        or text(field(expr, "left")) != text(cell)
        or text(field(expr, "operator")) != "="
        or b"/" in following.text
    ):
        return None
    stride = offset(field(expr, "right"), name)
    if stride not in (-1, 1):
        return None
    return cell.end_byte, following.end_byte, b"++;" if stride == 1 else b"--;"


def edits(funcs, report, header):
    """Only consume the exact view and lane referenced by the shared transfer."""
    for row in report["shared"]:
        for helper in row["helpers"]:
            for key, cell in [
                (helper["function"], row["cell"]),
                *((row["function"], r["cell"]) for r in helper["resets"]),
            ]:
                if key not in funcs:
                    continue
                fn = funcs[key]
                for decl in fn.nodes["init_declarator"]:
                    if text(field(decl, "value")) == cell and (
                        edit := _fold(fn, decl, header)
                    ):
                        yield edit
