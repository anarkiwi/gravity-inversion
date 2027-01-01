"""Fold a certified storage origin into the linker's address on a flat MOS target."""

from sidlifter import (
    moswindows,
    mosio,
)
from sidlifter.csyntax import names

_ACCESSORS = (
    ("read", "static uint8_t read_", "_at(uint16_t, uint16_t);"),
    ("store", "static void store_", "_at(uint16_t, uint16_t, uint8_t);"),
)


def _accessors(plain):
    """Yield the declaration, action and array of each typed accessor ``plain`` declares."""
    for line in plain.split("\n"):
        for action, head, tail in _ACCESSORS:
            if line.startswith(head) and line.endswith(tail):
                yield line, action, line[len(head) : -len(tail)]


def _body(code, declaration):
    """The parameter names and single statement of a matching typed definition."""
    head, _, types = declaration.removesuffix(");").partition("(")
    lines = code.split("\n")
    for line, statement, end in zip(lines, lines[1:], lines[2:]):
        if line.startswith(f"{head}(") and line.endswith(") {"):
            params = line[len(head) + 1 : -len(") {")].split(", ")
            params = [param.rpartition(" ") for param in params]
            typed = ", ".join(typ for typ, _, _ in params) == types
            if typed and statement.startswith("    ") and end == "}":
                return line, tuple(name for _, _, name in params), statement[4:]
    return None


def _view(plain, accessor, origin, members=()):
    declaration, action, array = accessor
    name = f"{action}_{array}_at"
    body = _body(plain, declaration)
    if not body:
        return None
    signature, params, statement = body
    if array in members:
        array = f"mlir_state.{array}"
    address = f"(unsigned){params[0]} + {params[1]}"
    indices = (
        f"(uint16_t)({address} - {origin}u)",
        f"((uint16_t)(({address}) - {origin}u))",
    )
    base = f"(uintptr_t)({array}) - {origin}u + (uint16_t)(a)"
    if action == "store":
        if statement not in (f"{array}[{i}] = {params[2]};" for i in indices):
            return None
        target = f"*(uint8_t *)(uintptr_t)({base} + (uint16_t)(i))"
        macro = f"#define {name}(a,i,v) ({target} = (uint8_t)(v))"
    else:
        if statement not in (f"return {array}[{i}];" for i in indices):
            return None
        macro = f"#define {name}(a,i) (((const uint8_t *)({base}))[(uint16_t)(i)])"
    return signature, statement, macro


_WIDE = frozenset(f"{sign}int{bits}_t" for sign in ("", "u") for bits in (16, 32, 64))
_POLICY = """#ifdef __mos__
#define GI_INLINE static inline __attribute__((always_inline))
#define GI_SHARED static __attribute__((noinline))
#else
#define GI_INLINE static inline
#define GI_SHARED static
#endif
"""


def _shared(lines):
    """``{line: name}`` of each shared tail's definition among the lines of C."""
    found = {}
    for at, line in enumerate(lines):
        words = line.partition("(")[0].split(" ")
        if words[0] == "static" and len(words) == 3 and line.endswith("{"):
            stem, _, part = words[2].rpartition("_part")
            if stem.startswith("mlir_") and part.isdecimal():
                found[at] = words[2]
    return found


def _helpers(code, maps):
    """Keep nested shared tails out of line unless the call passes multi-byte values."""
    lines = code.split("\n")
    shared = _shared(lines)
    for at in shared:
        if _WIDE.isdisjoint(names(lines[at])):
            body = "\n".join(lines[at + 1 : lines.index("}", at)])
            if not names(body).isdisjoint(shared.values()):
                lines[at] = lines[at].replace("static ", "GI_SHARED ", 1)

    moved = {n + _POLICY.count("\n"): loc for n, loc in maps.items()}
    maps.clear()
    maps.update(moved)
    return _POLICY + "\n".join(lines).replace("static inline ", "GI_INLINE ")


def _word_join(plain, before, after):
    join = "static uint16_t word_join(uint8_t, uint8_t);"
    if join not in plain or not (body := _body(plain, join)):
        return
    signature, (low, high), statement = body
    page = f"(uint16_t)((unsigned){high} << 8)"
    if statement in (f"return {page} | {low};", f"return ((({page})) | {low});"):
        before[join] = (
            "#ifdef __mos__\n"
            "#define word_join(l,h) ((uint16_t)((uint8_t)(l)|((uint16_t)(uint8_t)(h)<<8)))\n"
            "#else"
        )
        after.add(join)
        before[signature] = "#ifndef __mos__"


def _plain(code):
    """C without its ``#line`` directives."""
    return "\n".join(r for r in code.split("\n") if not r.startswith("#line "))


def apply(units, info, header=None):
    """Keep the portable function on hosts and inline the equivalent MOS memory access."""
    origins = {}
    mosio.apply(units, info)
    moswindows.apply(units, info)
    for key, code in units.items():
        if "static inline " in code or _shared(code.split("\n")):
            code = units[key] = _helpers(code, info["source_maps"][key])
        plain = _plain(code)
        before, after, replacements = {}, set(), {}
        _word_join(plain, before, after)
        for accessor in _accessors(plain):
            array = accessor[2]
            if array not in info["memory"] or array in ("a", "i", "v"):
                continue
            view = _view(
                plain,
                accessor,
                info["memory"][array][0],
                info.get("state", {}).get("members", ()),
            )
            if not view:
                continue
            signature, stmt, macro = view
            if header:
                symbol = f"GI_ORIGIN_{array}"
                origins[symbol] = info["memory"][array][0]
                literal = f" - {origins[symbol]}u"
                macro = macro.replace(literal, f" - {symbol}")
                replacements["    " + stmt] = "    " + stmt.replace(
                    literal, f" - {symbol}"
                )
            before[accessor[0]] = (
                f"#if defined(__mos__) && defined(GI_WRAP_POINTER)\n{macro}\n#else"
            )
            after.add(accessor[0])
            before[signature] = "#if !defined(__mos__) || !defined(GI_WRAP_POINTER)"
        if before:
            maps = info["source_maps"][key]
            units[key] = _guard(code, before, after, maps, replacements, header=header)
    if origins:
        _headers(info["headers"], origins)


def _headers(headers, origins):
    definitions = "".join(f"#define {k} {v}u\n" for k, v in origins.items())
    for k, text in headers.items():
        headers[k] = definitions + "#ifndef GI_ORIGINS_ONLY\n" + text + "#endif\n"


def _guard(code, before, after, maps, replacements, *, header):
    lines, adjusted = [], {}
    if replacements:
        lines.extend(
            (
                "#define GI_ORIGINS_ONLY",
                f'#include "{header}"',
                "#undef GI_ORIGINS_ONLY",
            )
        )
    closing = False
    for n, line in enumerate(code.splitlines(), 1):
        if line in before:
            lines.extend(before[line].splitlines())
            closing = line not in after
        lines.append(replacements.get(line, line))
        if n in maps:
            adjusted[len(lines)] = maps[n]
        if line in after or (closing and line == "}"):
            lines.append("#endif")
            closing = False
    maps.clear()
    maps.update(adjusted)
    return "\n".join(lines) + "\n"
