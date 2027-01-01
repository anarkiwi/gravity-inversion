"""Recover voice arguments from common lane subscripts in generated helpers."""

from collections import defaultdict
from sidlifter.csyntax import names, variables
from sidlifter.recovery.share_records import mentions, splice
from sidlifter.recovery.spelling import lane_array
from sidlifter.recovery.traversal import field, parse, text, walk
from sidlifter.recovery.voice_layout import lane_number


def direct(fn, calls, source):
    """Require complete direct call sites, without a separate prototype."""
    return (
        text(fn.body.parent).startswith("static ")
        and mentions(source, fn.name) == len(calls) + 1
        and all(
            len(field(c, "arguments").named_children) == len(fn.params) for c in calls
        )
    )


def candidate(fn, calls, arrays):
    """Recognize a unique unmodified voice index with literal lane actuals."""
    found = []
    for index, key in enumerate(fn.params):
        if (
            not fn.unique_byte(key)
            or fn.writes[key]
            or text(fn.bindings[key][0]) != "uint8_t " + key
        ):
            continue
        args = [field(c, "arguments").named_children[index] for c in calls]
        if not all(lane_number(text(a)) for a in args):
            continue
        lanes = {int(text(a)) for a in args}
        if len(lanes) < 2 or lanes != set(range(len(lanes))):
            continue
        fields = {
            text(field(n, "argument"))
            for n in fn.nodes["subscript_expression"]
            if text(field(n, "index")) == key and text(field(n, "argument")) in arrays
        }
        if len(fields) > 1 and all(
            arrays[a] == len(lanes) and not fn.bindings[a] for a in fields
        ):
            found.append((key, fields, args, len(lanes)))
    return found[0] if len(found) == 1 else None


def changes(fn, key, fields, args):
    """Use the lane number for arithmetic and references for storage."""
    decl = fn.bindings[key][0]
    yield decl.start_byte, decl.end_byte, "const struct voice_refs *voice"
    for ident in fn.ids[key]:
        if ident.start_byte < fn.body.start_byte:
            continue
        parent = ident.parent
        base = text(field(parent, "argument"))
        if parent.type == "subscript_expression" and base in fields:
            yield parent.start_byte, parent.end_byte, f"(*voice->{base})"
        else:
            yield ident.start_byte, ident.end_byte, "voice->lane"
    for arg in args:
        yield arg.start_byte, arg.end_byte, "&voice_refs[" + text(arg) + "]"


def declaration(fields, count):
    """Preserve byte storage and its original initialization and address identity."""
    members = "".join(f"  uint8_t *{k};\n" for k in fields)
    rows = []
    for lane in range(count):
        slots = ", ".join(f"&{key}[{lane}]" for key in fields)
        rows.append(f"    {{{lane}, {slots}}},")
    return (
        "struct voice_refs {\n  uint8_t lane;\n"
        + members
        + "};\n"
        + "static const struct voice_refs voice_refs[] = {\n"
        + "\n".join(rows)
        + "\n};\n"
    )


def transform(data):
    """Generate one view only when all candidate helpers agree on the domain."""
    if not data.isascii() or names(data) & {"voice_refs", "voice"}:
        return data, {}
    source = data.decode()
    root, funcs = parse(data)
    arrays = {k: n for k, n in variables(data).items() if n and lane_array(k)}
    if len(arrays) < 2:
        return data, {}
    calls = defaultdict(list)
    for n in walk(root):
        if n.type == "call_expression":
            calls[text(field(n, "function"))].append(n)
    edits = []
    roles = {}
    sizes = set()
    for name, fn in funcs.items():
        if not direct(fn, calls[name], source):
            continue
        match = candidate(fn, calls[name], arrays)
        if match:
            key, fields, args, count = match
            sizes.add(count)
            roles[name] = sorted(fields)
            edits.extend(changes(fn, key, fields, args))
    if len(sizes) != 1:
        return data, {}
    fields = sorted(set().union(*roles.values()))
    anchor = min(funcs[k].body.parent.start_byte for k in roles)
    if any(source.index("uint8_t " + key + "[") >= anchor for key in fields):
        return data, {}
    edits.append((anchor, anchor, declaration(fields, sizes.pop())))
    return splice(source, edits).encode(), roles
