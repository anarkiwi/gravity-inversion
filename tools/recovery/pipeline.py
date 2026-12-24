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
    local_names,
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
    local_names,
)


def views(source, header, name, verify, accept=None):
    """Select the first typed-view mode whose C64 object or run is accepted."""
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
            if accept and result != source:
                if not accept(result, header):
                    continue
            elif verify and result != source:
                path.write_text(result, encoding="utf8")
                if object_bytes(path, True) != original:
                    continue
            return result, dict(stats, mode=mode)
    return source, {"mode": "unchanged"}


def stages(name, verify, accept=None):
    """Every rewrite in order, each from a pair to a pair and its evidence."""

    def start(source, header):
        return (*initial.rewrite(source, header, name), {})

    def select(source, header):
        source, selection = views(source, header, name, verify, accept)
        return source, header, selection

    yield "initial", start
    yield "layout", layout_rewrite.rewrite
    yield "views", select
    for stage in PASSES:
        yield stage.__name__.rsplit(".", 1)[-1], stage.rewrite


def chain(source, header, name, verify, accept=None):
    """Apply the stages, keeping a stage only if its result is accepted."""
    stats = {"rejected": []}
    for label, rewrite in stages(name, verify, accept):
        result, extended, evidence = rewrite(source, header)
        changed = (result, extended) != (source, header)
        if changed and accept and not accept(result, extended):
            stats["rejected"].append(label)
            continue
        source, header, stats[label] = result, extended, evidence
    stats["mode"] = stats.get("views", {"mode": "none"})["mode"]
    return source, header, stats


def recover(path, *, verify_views=False, accept=None):
    """Return a self-contained reading pair and the evidence from each pass.

    With `accept`, a result it refuses is rebuilt stage by stage, each stage
    kept only if the pair it produces is accepted."""
    filename = path.with_name(path.stem.removesuffix("_play") + ".h")
    pair = path.read_text(encoding="utf8"), filename.read_text(encoding="utf8")
    source, header, stats = chain(*pair, filename.name, verify_views and not accept)
    if accept and (source, header) != pair and not accept(source, header):
        source, header, stats = chain(*pair, filename.name, verify_views, accept)
    return source, header, stats
