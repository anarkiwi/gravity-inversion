"""Expose word and pointer accessors on DI storage without moving mapped source lines."""

from tree_sitter import Query, QueryCursor

from sidlifter import (
    archive_access,
    mosviews,
    csyntax,
    wordstores,
)

_READS = Query(
    csyntax.C,
    """
(call_expression function: (identifier) @fn
 arguments: (argument_list
   (subscript_expression argument: [
      (identifier) @lo
      (field_expression argument: (identifier) @lo_owner field: (field_identifier) @lo)
   ] index: (_) @i)
   (subscript_expression argument: [
      (identifier) @hi
      (field_expression argument: (identifier) @hi_owner field: (field_identifier) @hi)
   ] index: (_) @j))) @join
(subscript_expression argument: (identifier) @array index: (_) @index) @element
""",
)


def _absolute(index, origin):
    """Recover a machine address from a casted, origin-relative unsigned index."""
    while index.type in ("parenthesized_expression", "cast_expression"):
        index = index.named_children[-1]
    if (
        index.type != "binary_expression"
        or csyntax.text(csyntax.field(index, "operator")) != "-"
    ):
        return None
    left, right = index.named_children
    while right.type in ("parenthesized_expression", "cast_expression"):
        right = right.named_children[-1]
    if csyntax.text(right) != f"{origin}u":
        return None
    return csyntax.text(left)


def _accessors(code, info, streams):
    words = {}
    members = set(info.get("state", {}).get("members", ()))
    edits, origins = [], {}
    for _, match in QueryCursor(_READS).matches(
        csyntax.PARSER.parse(code.encode()).root_node
    ):
        nodes = {k: v[0] for k, v in match.items()}
        text = {k: csyntax.text(v) for k, v in nodes.items()}
        if "join" in nodes:
            if any(
                text.get(lane + "_owner")
                != ("mlir_state" if text[lane] in members else None)
                for lane in ("lo", "hi")
            ):
                continue
            base = text["lo"].removesuffix("_lo")
            if (
                text["fn"] != "word_join"
                or text["lo"] != base + "_lo"
                or text["hi"] != base + "_hi"
                or text["i"] != text["j"]
                or nodes["i"].type not in ("identifier", "number_literal")
            ):
                continue
            words[base] = [text["lo"], text["hi"]]
            node, replacement = nodes["join"], f"word({base}, {text['i']})"
        else:
            name = text["array"]
            if name not in streams or name not in info["memory"]:
                continue
            origin = info["memory"][name][0]
            address = _absolute(nodes["index"], origin)
            if not address:
                continue
            origins[name] = origin
            node, replacement = nodes["element"], f"data_at({name}, {address})"
        edits.append((node.start_byte, node.end_byte, replacement.encode()))
    result = _replace(code.encode(), edits)
    macros = []
    if words:
        macros.append(archive_access.MACROS[archive_access.READ])
    if origins:
        macros.append(archive_access.MACROS[archive_access.DATA])
        macros.extend(f"#define {name}_ORG {value}u" for name, value in origins.items())
    if macros:
        info["words"] = words
        for key in info["headers"]:
            info["headers"][key] += "\n".join(macros) + "\n"
    return result


def _replace(data, edits):
    parts, last = [], 0
    for start, end, new in sorted(edits):
        if start >= last:
            parts.extend((data[last:start], new))
            last = end
    return b"".join((*parts, data[last:])).decode()


def apply(tables, code, info, *, header=None):
    """Keep provider names and locations while applying target-specific accessors."""
    if isinstance(code, str):
        streams = {t.points for t in tables if t.points}
        return wordstores.apply(_accessors(code, info, streams), info)
    mosviews.apply(code, info, header)
    return code
