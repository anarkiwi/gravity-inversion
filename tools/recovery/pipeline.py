"""Recover streams, records, typed storage and byte roles in generated players."""

from pathlib import Path
from tempfile import TemporaryDirectory

from wayward_eagle.census import census

from recovery import (
    arithmetic_roles,
    branch_roles,
    cells,
    global_roles,
    indirect,
    initial,
    layout_rewrite,
    modes,
    music,
    record_fields,
    registers,
    routines,
    state_fields,
    timers,
    typed_views,
)
from recovery.objects import object_bytes

PASSES = (
    indirect,
    record_fields,
    state_fields,
    timers,
    modes,
    global_roles,
    arithmetic_roles,
    branch_roles,
    music,
    cells,
    routines,
    registers,
)


def views(source, header, name, verify):
    """Select typed views, optionally requiring unchanged C64 object code."""
    if "\nCGEN_STORAGE\n" not in source:
        return source, {"mode": "none"}
    with TemporaryDirectory() as directory:
        path = Path(directory) / "lift.c"
        path.write_text(source, encoding="utf8")
        (path.parent / name).write_text(header, encoding="utf8")
        report = census(path, [path.parent, initial.C64])
        blocks = {
            site.detail.split()[0] for site in report.sites if site.cls == "raw-memory"
        }
        if not blocks:
            return source, {"mode": "none"}
        original = object_bytes(path, True) if verify else None
        for mode in ("both", "indexed", "fixed", "accessors"):
            result, _, stats = typed_views.rewrite(source, header, blocks, mode)
            if verify and result != source:
                path.write_text(result, encoding="utf8")
                if object_bytes(path, True) != original:
                    continue
            return result, dict(stats, mode=mode)
    return source, {"mode": "unchanged"}


def recover(path, *, verify_views=False):
    """Return a self-contained reading pair and the evidence from each pass."""
    filename = path.with_name(path.stem.removesuffix("_play") + ".h")
    source = path.read_text(encoding="utf8")
    header = filename.read_text(encoding="utf8")
    source, header = initial.rewrite(source, header, filename.name)
    source, header, layout = layout_rewrite.rewrite(source, header)
    source, selection = views(source, header, filename.name, verify_views)
    stats = {"layout": layout, "mode": selection["mode"], "views": selection}
    for stage in PASSES:
        source, header, stats[stage.__name__.rsplit(".", 1)[-1]] = stage.rewrite(
            source, header
        )
    return source, header, stats
