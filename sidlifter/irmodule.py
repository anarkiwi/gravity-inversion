"""Song data read sites of a translated player's generated C, from its LLVM IR.

clang lowers the C at -O0, so every C array read is one ``load`` and every write one
``store``, each with its source line. :func:`instrument` reports to sidlifter/eventlog.c every load
that may read a song data byte (a site) and every store to memory other than a local
(docs/eventlog.md)."""

import os
import string

import llvmlite.binding as llvm
from llvm_irbridge import lower_c
from llvm_irbridge.llvm import operands, split_type

from sidlifter import csyntax

SIZE = {"i1": 1, "i8": 1, "i16": 2, "i32": 4, "i64": 8, "ptr": 8}
LOCAL = "local"
GEP = "getelementptr "
SYMBOL = string.ascii_letters + string.digits + "_."
HOOKS = """declare void @cgen_ld(i32, ptr, i8)
declare void @cgen_st(ptr, i8)
declare void @cgen_region(ptr, i32, i32)
@cgen_site = internal global i32 0
@cgen_copy = external global i8
"""


def helper(name):
    """Whether a function is one of the generated C's read helpers: ``rdCj`` (a span's
    bounds-checked reader), ``rd``, ``cgen_rd`` and ``oob_rd``."""
    name = name.removeprefix("oob_").removeprefix("cgen_")
    return name == "rd" or csyntax.numbered(name, "rdC")


def read_helpers(text):
    """The read helpers a module's text defines."""
    functions = llvm.parse_assembly(text).functions
    return {f.name for f in functions if not f.is_declaration and helper(f.name)}


def symbol(text):
    """The unquoted symbol name ``text`` begins with, empty when there is none."""
    return text[: len(text) - len(text.lstrip(SYMBOL))]


def assigned(line):
    """``(value, instruction)`` of a line of IR, the value empty where it names none."""
    line = line.strip()
    value, equals, instruction = line.partition(" = ")
    named = equals and value.startswith("%")
    return (value, instruction) if named else ("", line)


def defined(line):
    """``(function, parameters)`` of a line that begins a definition, else None."""
    if not line.startswith("define "):
        return None
    _, _, rest = line.partition("@")
    name = symbol(rest)
    return name, rest[len(name) + 1 :].partition(")")[0]


def callee(instruction):
    """The function an instruction calls by name, else None."""
    kind, _, rest = instruction.partition("call ")
    name = symbol(rest.partition("@")[2])
    direct = kind in ("", "tail ", "musttail ", "notail ") and f"@{name}(" in rest
    return name if name and direct else None


def location(line):
    """The metadata number of a line's ``!dbg`` location, else None."""
    number = symbol(line.partition("!dbg !")[2])
    return int(number) if number else None


def positions(text):
    """``{metadata number: (line, column)}`` of the module's ``DILocation`` nodes."""
    out = {}
    for line in text.split("\n"):
        number, found, rest = line.partition(" = !DILocation(line: ")
        row, both, rest = rest.partition(", column: ")
        if found and both:
            out[int(number.removeprefix("!"))] = int(row), int(symbol(rest))
    return out


def types(text):
    """``{name: body}`` of the module's named types (``%struct.voice = type { i8, i8 }``)."""
    rows = (line.partition(" = type ") for line in text.split("\n") if line[:1] == "%")
    return {name: body for name, found, body in rows if found}


def _fields(ty, named=None):
    """The field types of a (packed) struct type, a named one by its body in ``named``."""
    ty = (named or {}).get(ty, ty)
    return operands(ty[2:-2] if ty.startswith("<{") else ty[1:-1])


def size(ty, named=None):
    """Byte size of an IR type (structs packed; named types by their bodies in ``named``)."""
    ty = (named or {}).get(ty, ty)
    if ty[0] == "[":
        n, rest = ty[1:].split(" x ", 1)
        return int(n) * size(rest[:-1], named)
    if ty[0] in "{<":
        return sum(size(f, named) for f in _fields(ty, named))
    return SIZE[ty]


def offset(ty, idx, named=None):
    """Byte offset of GEP indices ``idx`` over source element type ``ty`` (named types by
    their bodies in ``named``)."""
    off = idx[0] * size(ty, named)
    for i in idx[1:]:
        ty = (named or {}).get(ty, ty)
        if ty[0] in "{<":
            fields = _fields(ty, named)
            off += sum(size(f, named) for f in fields[:i])
            ty = fields[i]
        else:
            ty = ty[1:-1].split(" x ", 1)[1]
            off += i * size(ty, named)
    return off


def _unflagged(text):
    """The operands that follow ``getelementptr`` and its flags."""
    while text.startswith(("inbounds ", "nuw ", "nusw ")):
        text = text.partition(" ")[2]
    return text


def source_type(gep):
    """The source element type of a ``getelementptr`` instruction's or expression's text."""
    return split_type(_unflagged(gep.partition(GEP)[2]).removeprefix("("))[0]


def _gep(text):
    """Source type, untyped base pointer and trailing getelementptr operands."""
    ty, address, *indices = operands(_unflagged(text))
    return ty, split_type(address)[1], indices


def pointer(text, named=None):
    """``(global, byte offset or None)`` of a pointer operand's text; None for a value; named
    types by their bodies in ``named``."""
    text = text.strip()
    if not text.startswith(GEP):
        name = symbol(text[1:])
        return (name, 0) if name and text == f"@{name}" else None
    ty, address, indices = _gep(_unflagged(text.removeprefix(GEP))[1:-1])
    base = pointer(address, named)
    if base is None or base[1] is None or not indices:
        return base
    idx = [split_type(operand)[1] for operand in indices]
    if not all(i.removeprefix("-").isdecimal() for i in idx):
        return base[0], None
    return base[0], base[1] + offset(ty, [int(i) for i in idx], named)


def lower(c_paths, includes=(), defines=(), passes=False):
    """The LLVM IR text of a C file, or of translation units (a sequence of paths) each lowered
    and linked by ``llvm-link`` ($LLVM_LINK), at -O0 with line tables; with ``passes`` open to
    function passes, its values named."""
    paths = [c_paths] if isinstance(c_paths, (str, os.PathLike)) else c_paths
    flags = ["-O0", "-gline-tables-only", "-fno-builtin"]
    if passes:
        flags += ["-Xclang", "-disable-O0-optnone", "-fno-discard-value-names"]
    flags += [f"-I{os.path.abspath(i)}" for i in includes] + [f"-D{d}" for d in defines]
    return lower_c(
        paths,
        flags,
        clang=os.environ.get("CLANG", "clang"),
        linker=os.environ.get("LLVM_LINK", "llvm-link"),
    )


def target():
    """The native target machine, position-independent."""
    llvm.initialize_native_target()
    llvm.initialize_native_asmprinter()
    return llvm.Target.from_default_triple().create_target_machine(reloc="pic")


def compile_object(text, path):
    """Compile IR text to a position-independent native object at ``path``."""
    mod = llvm.parse_assembly(text)
    mod.verify()
    with open(path, "wb") as f:
        f.write(target().emit_object(mod))


def globals_of(text):
    """``{name: byte size}`` of the module's defined global variables."""
    named, out = types(text), {}
    for line in text.split("\n"):
        name = symbol(line[1:])
        if name and line.startswith(f"@{name} = "):
            word, _, rest = line.partition(" = ")[2].partition(" ")
            while rest and word not in ("global", "constant"):
                word, _, rest = rest.partition(" ")
            if rest:
                out[name] = size(split_type(rest)[0], named)
    return out


def shadow(table, part):
    """The name of the bytes ``part`` of the elements of pointer table ``table`` are
    (:func:`instrument`)."""
    return f"cgen_pt.{table}.{part}"


def instrument(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    text, regions, kinds, helpers=(), copies=(), tables=None, *, outputs=None
):  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    """``(IR text, [(function, line, column, kind)])``: ``text`` reporting each site's reads
    (``cgen_ld``), stores (``cgen_st``), ``regions`` (``{global: {byte offset: origin}}``, each
    run to the next) and copies for sidlifter/eventlog.c; kinds from ``kinds``, else ``table``.
    With outputs, record io_write source locations and tag each write with its site.
    A read of an element of a table of pointers ``tables`` (``{global: [bytes per element]
    per part]}``) reads its parts' bytes, arrays :func:`shadow` names.
    """
    lines, locs = text.split("\n"), positions(text)
    sizes, sites, out, named = globals_of(text), [], [], types(text)
    tables = tables or {}
    sizes.update(
        (shadow(g, j), len(b))
        for g, parts in tables.items()
        for j, b in enumerate(parts)
    )
    fn, bases, arg, pending = None, {}, None, False

    def base(ptr):
        """``(global, offset or None)``, LOCAL, or None for a pointer from memory."""
        return bases.get(ptr) if ptr.startswith("%") else pointer(ptr, named)

    def loc(line):
        number = location(line)
        return (fn, *((0, 0) if number is None else locs[number]))

    def site(line):
        sites.append((*loc(line), kinds.get(loc(line), "table")))
        return len(sites) - 1

    def at(line):
        """The site operand of a read at ``line``: a helper's caller's."""
        if fn not in helpers:
            return str(site(line))
        s = f"%cg.s{len(out)}"
        out.append(f"  {s} = load i32, ptr @cgen_site, align 4")
        return s

    def held(ptr):
        b = base(ptr)
        return b is None or (b != LOCAL and b[0] in regions)

    for line in lines:
        d = defined(line)
        if d:
            fn, bases = d[0], {}
            arg = "%" + symbol(d[1].partition("%")[2])
        value, ins = assigned(line)
        if ins.startswith("alloca"):
            bases[value] = LOCAL
        elif ins.startswith(GEP):
            b = base(_gep(ins.removeprefix(GEP))[1])
            bases[value] = b if b in (None, LOCAL) else (b[0], None)
        call = callee(ins)
        if outputs is not None and call == "io_write":
            out.append(f"  store i32 {len(outputs)}, ptr @cgen_output, align 4")
            outputs.append(loc(line))
        if ins.startswith("store i8 "):
            stored, ptr = (split_type(x)[1] for x in operands(ins[len("store ") :])[:2])
            if base(ptr) != LOCAL:
                out.append(f"  call void @cgen_st(ptr {ptr}, i8 {stored})")
        if call in helpers and fn not in helpers:
            out.append(f"  store i32 {site(line)}, ptr @cgen_site, align 4")
        if fn in copies and ins.startswith("ret "):
            out.append("  store i8 %cg.old, ptr @cgen_copy, align 1")
        out.append(line)
        if d and fn in copies:
            pending = True
            continue
        if pending:
            pending = False
            enter = [
                "  %cg.old = load i8, ptr @cgen_copy, align 1",
                f"  %cg.copy = add i8 {arg}, 1",
                "  store i8 %cg.copy, ptr @cgen_copy, align 1",
            ]
            if line.startswith(f"{symbol(line) or ' '}:"):
                out += enter
            else:
                out[-1:-1] = enter
        if not ins.startswith(("load i8, ", "load ptr, ")):
            continue
        ptr = split_type(operands(ins)[1])[1]
        if ins.startswith("load i8, "):
            if held(ptr):
                out.append(
                    f"  call void @cgen_ld(i32 {at(line)}, ptr {ptr}, i8 {value})"
                )
            continue
        b = base(ptr)
        if b not in (None, LOCAL) and b[0] in tables:
            s, v = at(line), f"%cg.p{len(out)}"
            out += [
                f"  {v}.a = ptrtoint ptr {ptr} to i64",
                f"  {v}.d = sub i64 {v}.a, ptrtoint (ptr @{b[0]} to i64)",
                f"  {v}.k = udiv i64 {v}.d, {SIZE['ptr']}",
            ]
            for j in range(len(tables[b[0]])):
                out += [
                    f"  {v}.{j} = getelementptr i8, ptr @{shadow(b[0], j)}, i64 {v}.k",
                    f"  {v}.{j}.v = load i8, ptr {v}.{j}, align 1",
                    f"  call void @cgen_ld(i32 {s}, ptr {v}.{j}, i8 {v}.{j}.v)",
                ]
    reg = []
    for g, runs in regions.items():
        ends = sorted(runs)[1:] + [sizes.get(g)]
        for o, end in zip(sorted(runs), ends):
            if end is not None:
                ptr = f"getelementptr (i8, ptr @{g}, i64 {o})"
                reg.append(
                    f"  call void @cgen_region(ptr {ptr}, i32 {end - o}, i32 {runs[o]})"
                )
    out += [
        f"@{shadow(g, j)} = internal constant [{len(b)} x i8] [{', '.join(f'i8 {x}' for x in b)}]"
        for g, parts in tables.items()
        for j, b in enumerate(parts)
    ]
    if outputs is not None:
        out.append("@cgen_output = external global i32")
    out += [HOOKS, "define void @cgen_regions() {", *reg, "  ret void", "}"]
    return "\n".join(out) + "\n", sites
