"""Expose automatically inferred record columns and saved positions in lifted C."""

from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys
import subprocess
from tqdm import tqdm
from recovery.derive_layout import summarize
from recovery.layout_types import infer
from recovery.layout_locals import local_names
from recovery.index_flow import Flow, halves, strip, operator, storage
from recovery.traversal import text, field, arguments, parse
from recovery.share_records import splice


def unique(base, taken):
    """Reserve an identifier without shadowing the input."""
    candidate = base
    i = 1
    while candidate in taken:
        i += 1
        candidate = base + "_" + str(i)
    taken.add(candidate)
    return candidate


def effects(flow):
    """Identify unmodified bytes reaching a single named register."""
    sinks = defaultdict(set)
    for fn in flow.funcs.values():
        for call in fn.nodes["call_expression"]:
            args = arguments(call)
            if len(args) != 2 or text(field(call, "function")) != "io_write":
                continue
            register = re.match(r"SID_(?:V_)?(\w+)", text(args[0]))
            if register:
                for src in flow.resolve(fn, args[1]):
                    if not src.change:
                        sinks[src.cell].add(register[1].lower())
    return {k: next(iter(v)) for k, v in sinks.items() if len(v) == 1}


def columns(layout, flow, taken):
    """Use a shared stem for each layout and distinguish pointer byte order."""
    names = {}
    stems = {}
    kinds = Counter()
    sinks = effects(flow)
    tables = layout["tables"]
    order = {name: i for i, name in enumerate(layout["types"])}
    for group in layout["records"]:
        fields = sorted((k for k in group if k in tables), key=order.get)
        kind = (
            "stream" if any(tables[k]["kind"] == "indirect" for k in fields) else "rows"
        )
        kinds[kind] += 1
        stem = kind + str(kinds[kind])
        stems.update(dict.fromkeys(group, stem))
        for a, b in layout["pairs"]:
            if a in group and b in group:
                role = "addr" if a in tables else "base"
                pair = unique(stem + "_" + role, taken)
                names[a] = unique(pair + "_lo", taken)
                names[b] = unique(pair + "_hi", taken)
        counts = Counter()
        for key in fields:
            if key in names or not re.fullmatch(r"table\d+|O\d+_\d+|K\d+", key):
                continue
            role = "field" if tables[key]["kind"] == "indirect" else "col"
            counts[role] += 1
            names[key] = unique(
                stem + "_" + sinks.get(key, role + str(counts[role])), taken
            )
    return names, stems


def positions(layout, names, stems, taken):
    """Tie a position and its saved copies to their actual read targets."""
    cursors = layout["cursors"]
    for key, info in cursors.items():
        if info["role"] != "position" or not key.isidentifier():
            continue
        targets = {
            stems[t]
            for t in info["targets"]
            if t in stems
            and any(
                key in group
                for group in layout["tables"].get(t, {}).get("selectors", ())
            )
        }
        if not targets:
            targets = {stems[t] for t in info["targets"] if t in stems}
        stem = next(iter(targets)) if len(targets) == 1 else stems.get(key, "stream")
        if key not in names:
            names[key] = unique(stem + "_pos", taken)
    for key, info in cursors.items():
        if info["role"] == "saved position" and key.isidentifier():
            names[key] = unique(
                "saved_" + names.get(info["restores"], "position"), taken
            )


def rename(code, names):
    """Rewrite complete identifiers outside strings, characters and comments."""
    return re.sub(
        r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b[A-Za-z_]\w*\b""",
        lambda m: names.get(m[0], m[0]),
        code,
        flags=re.S,
    )


def scoped(source, flow, locals_by_fn):
    """Apply only complete function-local substitutions, including declarations."""
    edits = []
    for key, mapping in locals_by_fn.items():
        node = flow.funcs[key].body.parent
        body = text(node)
        existing = set(re.findall(r"\b\w+\b", body))
        if set(mapping.values()) & existing or len(set(mapping.values())) != len(
            mapping
        ):
            raise ValueError((key, mapping))
        edits.append((node.start_byte, node.end_byte, rename(body, mapping)))
    return splice(source, edits)


def access(node, names):
    """Recognize a view-relative byte lookup with its own explicit origin."""
    name = storage(node)
    expr = field(node, "index")
    if (
        name not in names
        or expr.type != "cast_expression"
        or text(field(expr, "type")) != "uint16_t"
    ):
        return None
    offset = strip(expr)
    if operator(offset) != "-" or text(field(offset, "right")) != name + "_ORG":
        return None
    return name, text(field(offset, "left"))


def readers(source, names, taken):
    """Express modular address translation once per physical field."""
    edits = []
    helpers = {}
    definitions = []
    for fn in parse(source.replace("CGEN_STORAGE", " " * 12).encode())[1].values():
        for node in fn.nodes["subscript_expression"]:
            hit = access(node, names)
            if not hit or (edits and node.start_byte < edits[-1][1]):
                continue
            name, arg = hit
            if name not in helpers:
                helpers[name] = unique("read_" + names[name], taken)
                definitions.append(
                    f"#define {helpers[name]}(addr) {name}[(uint16_t)((addr) - {name}_ORG)]"
                )
            edits.append((node.start_byte, node.end_byte, f"{helpers[name]}({arg})"))
    return splice(source, edits), definitions


def addresses(source, pairs, names, taken):
    """Name low/high address assembly with a common side-effect-free index."""
    edits = []
    helpers = {}
    for fn in parse(source.replace("CGEN_STORAGE", " " * 12).encode())[1].values():
        for node in fn.nodes["binary_expression"]:
            if not (parts := halves(node)) or operator(node) != "|":
                continue
            lo, hi = map(strip, parts)
            pair = (storage(lo), storage(hi))
            if pair not in pairs or pair[0] not in names:
                continue
            index = text(field(lo, "index"))
            if index != text(field(hi, "index")) or not (
                index.isidentifier() or index.isdecimal()
            ):
                continue
            body = text(node).replace("[" + index + "]", "[(idx)]").replace("\n", " ")
            if body.count("[(idx)]") != 2 or "/*" in body or "//" in body:
                continue
            if body not in helpers:
                helpers[body] = unique(
                    "load_" + names[pair[0]].removesuffix("_lo"), taken
                )
            edits.append((node.start_byte, node.end_byte, f"{helpers[body]}({index})"))
    return splice(source, edits), [
        f"#define {func}(idx) ({body})" for body, func in helpers.items()
    ]


def format_changes(source, original):
    """Format only the lines affected by the substitutions."""
    if source == original:
        return source
    existing = set(original.splitlines())
    lines = [
        f"--lines={i}:{i}"
        for i, line in enumerate(source.splitlines(), 1)
        if len(line) > 80 and line not in existing and not line.startswith("#")
    ]
    if not lines:
        return source
    return subprocess.check_output(
        ["clang-format", "--style=LLVM", *lines], input=source, text=True
    )


def extend_header(header, used, defs):
    """Keep public symbols and view addressing private to the generated header."""
    aliases = [f"#define {v} {k}" for k, v in sorted(used.items())]
    added = "\n".join(aliases + defs)
    prefix, guard, suffix = header.rpartition("#endif")
    if guard and not suffix.strip() and header.startswith("#ifndef"):
        header = prefix + added + "\n" + guard + suffix
    else:
        header = header.rstrip() + "\n" + added + "\n"
    return header


def rewrite(source, header):
    """Retain all existing storage and external names at preprocessing time."""
    flow = Flow(source, infer(source, header), header)
    layout = summarize(flow.collect())
    taken = set(re.findall(r"\b\w+\b", source + "\n" + header))
    names, stems = columns(layout, flow, taken)
    positions(layout, names, stems, taken)
    local = local_names(flow, names)
    for mapping in local.values():
        taken.update(mapping.values())
    result = scoped(source, flow, local)
    views = {k: v for k, v in names.items() if k in layout["tables"]}
    result, defs = readers(result, views, taken)
    result, words = addresses(result, layout["pairs"], names, taken)
    defs.extend(words)
    for key in list(names):
        for suffix in ("_ORG", "_LEN", "_INIT", "_ADC", "_SBC"):
            if key + suffix in taken and key + suffix in result:
                names[key + suffix] = unique(names[key] + suffix, taken)
    result = rename(result, names)
    tokens = set(re.findall(r"\b\w+\b", result))
    used = {k: v for k, v in names.items() if v in tokens}
    if result != source and (used or defs):
        header = extend_header(header, used, defs)
    return (
        format_changes(result, source),
        header,
        {"globals": used, "locals": local, "readers": defs},
    )


def run(root, dest):
    """Emit independent C/header pairs for the complete input cohort."""
    dest.mkdir(parents=True, exist_ok=True)
    bindings = {}
    for src in tqdm(sorted(root.glob("*/lift.c")), unit="lift"):
        key = src.parent.name
        folder = dest / key
        folder.mkdir(exist_ok=True)
        body, hdr, bindings[key] = rewrite(
            src.read_text(encoding="ascii"),
            src.with_suffix(".h").read_text(encoding="ascii"),
        )
        (folder / "lift.c").write_text(body, encoding="ascii")
        (folder / "lift.h").write_text(hdr, encoding="ascii")
    (dest / "bindings.json").write_text(
        json.dumps(bindings, indent=2), encoding="ascii"
    )


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
