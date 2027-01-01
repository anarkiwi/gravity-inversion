"""Preserve byte-indexed register writes on the flat, wrapping MOS target."""

from tree_sitter import Query, QueryCursor

from sidlifter import csyntax

_INDEXED = Query(
    csyntax.C,
    """(expression_statement
         (call_expression
            function: (identifier) @name
            arguments: (argument_list .
                [(binary_expression
                    left: [(parenthesized_expression (subscript_expression) @index)
                           (identifier) @index]
                    operator: "+"
                    right: (number_literal) @base)
                 (binary_expression
                    left: (identifier) @base
                    operator: "+"
                    right: [(identifier) @index (subscript_expression) @index])] @address
                . (_) .)) @call
         (#eq? @name "io_write"))""",
)
_MUTATION = Query(csyntax.C, "[(assignment_expression) (update_expression)] @change")
_HEADER = """#if defined(__mos__) && defined(GI_WRAP_POINTER)
#define GI_IO_WRITE_AT(b,i,v) (((volatile uint8_t *)(uintptr_t)(b))[(uint16_t)(i)] = (uint8_t)(v))
#else
#define GI_IO_WRITE_AT(b,i,v) io_write((b) + (i), (v))
#endif
"""


def _byte_parameter(node):
    """An EmitC parameter used directly as a byte index."""
    owner = node.parent
    while owner and owner.type != "function_definition":
        owner = owner.parent
    if not owner:
        return False
    signature = csyntax.field(owner, "declarator")
    params = csyntax.field(signature, "parameters")
    return bool(params) and any(
        csyntax.text(csyntax.field(arg, "type")) == "uint8_t"
        and csyntax.text(csyntax.field(arg, "declarator")) == csyntax.text(node)
        for arg in params.named_children
    )


def apply(units, info):
    """Expose base and index without changing host callbacks or evaluating arguments twice."""
    for key, code in units.items():
        if "io_write(" not in code or "GI_IO_WRITE_AT" in code:
            continue
        data = code.encode()
        tree = csyntax.PARSER.parse(data)
        defines = csyntax.defines(code)
        pieces, last = [], 0
        for _, match in QueryCursor(_INDEXED).matches(tree.root_node):
            base = csyntax.text(match["base"][0])
            literal = defines.get(base, base)
            if not literal.endswith("u") or csyntax.integer(literal[:-1]) is None:
                continue
            if QueryCursor(_MUTATION).captures(match["call"][0]):
                continue
            operand = match["index"][0]
            if operand.type == "identifier" and not _byte_parameter(operand):
                continue
            index = csyntax.text(operand)
            start, end = match["call"][0].start_byte, match["address"][0].end_byte
            if b"\n" in data[start:end]:
                continue
            pieces.extend(
                (data[last:start], f"GI_IO_WRITE_AT({base}, ({index})".encode())
            )
            last = end
        if pieces:
            units[key] = _HEADER + b"".join((*pieces, data[last:])).decode()
            maps = info["source_maps"][key]
            offset = _HEADER.count("\n")
            info["source_maps"][key] = {n + offset: loc for n, loc in maps.items()}
