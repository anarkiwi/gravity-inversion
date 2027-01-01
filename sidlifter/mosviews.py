"""Fold a certified storage origin into the linker's address on a flat MOS target."""

import re
from sidlifter import (
    moswindows,
    mosio,
)

_DECL = re.compile(
    r"^static (?:uint8_t|void) ((read|store)_(\w+)_at)\(uint16_t, uint16_t(?:, uint8_t)?\);$",
    re.M,
)
_LINE = re.compile(r'^#line \d+ "[^"]+"\n', re.M)


def _body(code, declaration):
    """The parameter names and single statement of a matching typed definition."""
    head, params = declaration[:-2].split("(")
    args = ", ".join(typ + r" (\w+)" for typ in params.split(", "))
    match = re.search(rf"^({head}\({args}\) \{{)\n    (.+)\n\}}$", code, re.M)
    if match:
        return match[1], match.groups()[1:-1], match.groups()[-1]
    return None


def _view(plain, match, origin, members=()):
    name, action, array = match.groups()
    body = _body(plain, match[0])
    if not body:
        return None
    signature, params, statement = body
    if len(params) != 2 + (action == "store"):
        return None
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


_SHARED = re.compile(r"^static \w+ (mlir_\w+_part\d+)\([^\n]*\{(.*?\n\})", re.M | re.S)
_WIDE = re.compile(r"\bu?int(?:16|32|64)_t\b")
_CALL = re.compile(r"\b(mlir_\w+_part\d+)\(")
_POLICY = """#ifdef __mos__
#define GI_INLINE static inline __attribute__((always_inline))
#define GI_SHARED static __attribute__((noinline))
#else
#define GI_INLINE static inline
#define GI_SHARED static
#endif
"""


def _helpers(code, maps):
    """Keep nested shared tails out of line unless the call passes multi-byte values."""
    shared = {match[1] for match in _SHARED.finditer(code)}

    def policy(match):
        signature = match[0].partition("{")[0]
        if not _WIDE.search(signature) and not shared.isdisjoint(
            _CALL.findall(match[2])
        ):
            return match[0].replace("static ", "GI_SHARED ", 1)
        return match[0]

    moved = {n + _POLICY.count("\n"): loc for n, loc in maps.items()}
    maps.clear()
    maps.update(moved)
    return _POLICY + _SHARED.sub(policy, code).replace("static inline ", "GI_INLINE ")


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


def apply(units, info, header=None):
    """Keep the portable function on hosts and inline the equivalent MOS memory access."""
    origins = {}
    mosio.apply(units, info)
    moswindows.apply(units, info)
    for key, code in units.items():
        if "static inline " in code or _SHARED.search(code):
            code = units[key] = _helpers(code, info["source_maps"][key])
        plain = _LINE.sub("", code)
        before, after, replacements = {}, set(), {}
        _word_join(plain, before, after)
        for match in _DECL.finditer(plain):
            array = match[3]
            if array not in info["memory"] or array in ("a", "i", "v"):
                continue
            view = _view(
                plain,
                match,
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
            before[match[0]] = (
                f"#if defined(__mos__) && defined(GI_WRAP_POINTER)\n{macro}\n#else"
            )
            after.add(match[0])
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
