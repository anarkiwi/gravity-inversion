"""Use wrapped MOS byte addressing for immutable windows with certified bounds."""

from pathlib import Path

from sidlifter import csyntax

_GUARD = "#if defined(__mos__) && defined(GI_WRAP_POINTER)"


def flags(source):
    """Request non-inbounds pointer arithmetic in units using a biased window."""
    if _GUARD in Path(source).read_text(encoding="utf-8"):
        return ("-fwrapv-pointer", "-DGI_WRAP_POINTER")
    return ()


def _aliases(code, origins):
    names = csyntax.names(code)
    for array, base in origins.items():
        if (
            f"extern const uint16_t {base};" in code
            and f"extern const uint8_t {array}[];" in code
            and f"GI_{array}" not in names
            and f"GI_{base}" not in names
        ):
            yield array, base


def apply(units, info):
    """Fold the origin into the array pointer only on the flat, wrapping target."""
    origins = info.get("window_origins")
    if not origins:
        return
    for key, code in units.items():
        windows = list(_aliases(code, origins))
        if not windows:
            continue
        aliases = {name: f"GI_{name}" for pair in windows for name in pair}
        macros = [_GUARD]
        for array, base in windows:
            macros.extend(
                (
                    f"#define GI_{array} ((const uint8_t *)((uintptr_t){array} - {base}))",
                    f"#define GI_{base} 0u",
                )
            )
        macros.append("#else")
        macros.extend(f"#define {alias} {name}" for name, alias in aliases.items())
        macros.append("#endif")
        body = csyntax.rename(code, aliases)
        for array, base in windows:
            for name, typ, suffix in (
                (array, "uint8_t", "[];"),
                (base, "uint16_t", ";"),
            ):
                decl = f"extern const {typ} "
                body = body.replace(decl + aliases[name] + suffix, decl + name + suffix)
        units[key] = "\n".join(macros) + "\n" + body
        maps = info["source_maps"][key]
        info["source_maps"][key] = {n + len(macros): loc for n, loc in maps.items()}
