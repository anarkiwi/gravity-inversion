"""Recover streams, records, typed storage and byte roles in generated players."""

from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from c_clearly.census import census

from sidlifter import accessors
from sidlifter.recovery import (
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
    record_views,
    registers,
    routines,
    state_fields,
    timers,
    typed_views,
)
from sidlifter.recovery.objects import object_bytes

MODES = ("both", "rows", "indexed", "fixed", "accessors")
TRIALS = (
    ("both", True),
    ("rows", True),
    ("both", False),
    ("rows", False),
    *((mode, True) for mode in MODES[2:]),
)
#: The passes that ask which arrays are state (:func:`accessors.state`).
STATE = (
    state_fields,
    timers,
    modes,
    global_roles,
    arithmetic_roles,
    branch_roles,
    music,
)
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


def raw(directory, source, header, name):
    """Write a pair and return the array of each raw-memory subscript in it."""
    path = Path(directory) / "lift.c"
    path.write_text(source, encoding="utf8")
    (path.parent / name).write_text(header, encoding="utf8")
    report = census(path, [path.parent, initial.C64])
    return path, [s.detail.split()[0] for s in report.sites if s.cls == "raw-memory"]


def views(source, header, name, verify, accept=None):
    """Select the first typed-view mode whose C64 object or run is accepted."""
    if "\nCGEN_STORAGE\n" not in source:
        return source, {"mode": "none"}
    with TemporaryDirectory() as directory:
        path, sites = raw(directory, source, header, name)
        blocks = set(sites)
        if not blocks:
            return source, {"mode": "none"}
        if accept:
            return selected(source, header, sorted(blocks), accept)
        original = object_bytes(path, True) if verify else None
        for mode in MODES:
            result, _, stats = typed_views.rewrite(source, header, blocks, mode)
            if verify and result != source:
                path.write_text(result, encoding="utf8")
                if object_bytes(path, True) != original:
                    continue
            return result, dict(stats, mode=mode)
    return source, {"mode": "unchanged"}


def records(source, header, name):
    """Type pointer records unless that leaves more raw-memory subscripts."""
    result, extended, stats = record_views.rewrite(source, header)
    if (result, extended) != (source, header):
        with TemporaryDirectory() as directory:
            before = len(raw(directory, source, header, name)[1])
            if len(raw(directory, result, extended, name)[1]) > before:
                return source, header, {"sites": {}, "refused": stats["sites"]}
    return result, extended, stats


def selected(source, header, blocks, accept):
    """Type every block by the first mode accepted for it.

    Each mode is offered for all blocks still untyped, then for one block
    at a time, on top of the views already kept; a refused mode that read
    byte sums through their conversions is offered again without."""
    chosen, used, refused = {}, {}, set()
    for mode, proven in TRIALS:
        left = [block for block in blocks if block not in chosen]
        for group in [left, *([[b] for b in left] if len(left) > 1 else [])]:
            group = {block for block in group if block not in chosen}
            result = typed_views.rewrite(source, header, group, mode, proven)
            if result[0] == source or result[0] in refused:
                continue
            if accept(result[0], header):
                source = result[0]
                chosen.update(dict.fromkeys(sorted(group), mode))
                used.setdefault(mode, result[2])
            else:
                refused.add(result[0])
    if not chosen:
        return source, {"mode": "unchanged"}
    mode = next(iter(used))
    return source, dict(used[mode], mode=mode, blocks=chosen)


def settled(source, header):
    """Run the cell pass until a round leaves the pair as it found it."""
    seen, stats = set(), {}
    while (source, header) not in seen:
        seen.add((source, header))
        source, header, found = cells.rewrite(source, header)
        stats = stats or found
    return source, header, stats


def stages(name, verify, accept=None, arrays=None):
    """Every rewrite in order, each from a pair to a pair and its evidence."""

    def start(source, header):
        return (*initial.rewrite(source, header, name, arrays=arrays), {})

    def select(source, header):
        source, selection = views(source, header, name, verify, accept)
        return source, header, selection

    yield "initial", start
    yield "layout", layout_rewrite.rewrite
    yield "views", select
    for stage in PASSES:
        known = {"arrays": arrays} if stage in STATE else {}
        yield stage.__name__.rsplit(".", 1)[-1], partial(stage.rewrite, **known)
    yield "record_views", lambda source, header: records(source, header, name)
    yield "cells_after_locals", settled


def chain(source, header, name, verify, accept=None, *, arrays=None):
    """Apply the stages, keeping a stage only if its result is accepted."""
    stats = {"rejected": []}
    for label, rewrite in stages(name, verify, accept, arrays):
        result, extended, evidence = rewrite(source, header)
        changed = (result, extended) != (source, header)
        if changed and accept and not accept(result, extended):
            stats["rejected"].append(label)
            continue
        source, header, stats[label] = result, extended, evidence
    stats["mode"] = stats.get("views", {"mode": "none"})["mode"]
    return source, header, stats


def recover(path, *, verify_views=False, accept=None, info=None):
    """Return a self-contained reading pair and the evidence from each pass.

    With `accept`, a result it refuses is rebuilt stage by stage, each stage
    kept only if the pair it produces is accepted. `info` is the lift's, by
    default the info.json beside it; its words are read as bytes."""
    filename = path.with_name(path.stem.removesuffix("_play") + ".h")
    if info is None:
        info = accessors.beside(path)
    arrays = accessors.state(info)
    source = accessors.bytewise(path.read_text(encoding="utf8"), info)
    pair = source, filename.read_text(encoding="utf8")
    source, header, stats = chain(
        *pair, filename.name, verify_views and not accept, arrays=arrays
    )
    if accept and (source, header) != pair and not accept(source, header):
        source, header, stats = chain(
            *pair, filename.name, verify_views, accept, arrays=arrays
        )
    return source, header, stats
