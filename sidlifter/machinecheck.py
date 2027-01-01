"""Check the native event stream and compiled C64 execution of a machine set."""

from collections import Counter
from pathlib import Path
import tempfile

import numpy as np

from sidlifter import (
    eventlog,
    sidtrace,
    transliterate,
)


def _events(path, psid, info, mask):
    outputs = []
    player = eventlog.Player(
        path,
        path.parent,
        mask,
        cells=eventlog.promoted_cells(info),
        tables=eventlog.pointer_tables(info.get("ptr_tables"), psid),
        outputs=outputs,
        driver=True,
        memory=info.get("memory"),
    )
    if max(len(player.sites), len(outputs)) > 65536:
        raise ValueError("event site exceeds uint16_t")
    return player, outputs


def owners(records, sites, steps, users=None):
    """Count each event once at its step or the consumers of a scheduled read."""
    counts = Counter()
    ids, n = np.unique(records["site"], return_counts=True)
    for i, count in zip(ids, n):
        fn = sites[i][0]
        if fn.startswith("step_") and fn[5:] in steps:
            owner = fn[5:]
        elif users is None:
            raise ValueError(f"output outside a machine at {sites[i]}")
        else:
            owner = users.get(sites[i][:3], "scheduler")
        counts[owner] += int(count)
    return dict(counts)


def _rows(rec, k):
    events = rec[rec["kind"] == k]
    return np.stack([events["frame"], events["addr"], events["value"]], axis=1)


def compare_events(before, after, ref):
    """Require identical ordered reads and writes, checking SID writes against the PSID."""
    for k, label in ((eventlog.READ, "song reads"), (eventlog.SIDW, "SID writes")):
        actual = _rows(after, k)
        if not np.array_equal(_rows(before, k), actual):
            raise ValueError(f"machine {label} differ from generated player")
        if k == eventlog.SIDW and not np.array_equal(actual, eventlog.flat(ref)):
            raise ValueError("machine SID writes differ from PSID")
    if not np.array_equal(
        before["kind"][before["kind"] != eventlog.CELL],
        after["kind"][after["kind"] != eventlog.CELL],
    ):
        raise ValueError("machine reads and writes interleaved differently")


def _native(out, psid, info, mask, run):
    records = []
    h = (out / "gen.h").read_text(encoding="utf8")
    with tempfile.TemporaryDirectory() as tmp:
        for stem in ("gen", "machines"):
            folder = Path(tmp) / stem
            folder.mkdir()
            c = (out / f"{stem}.c").read_text(encoding="utf8")
            (path,) = transliterate.write(folder, c, h, "gen.h")
            player, outputs = _events(path, psid, info, mask)
            records.append(player.run(*run))
    return records, player.sites, outputs


def _check_prg(out, psid, frames, song, ref):
    prg = transliterate.compile_prg([out / "machines.c"], "machines")
    got = sidtrace.trace_prg(
        str(prg), frames, song, sid_model=sidtrace.header_model(psid)
    )
    bad = sidtrace.first_divergence(ref, got)
    if bad:
        raise ValueError(f"machine PRG differs from PSID: {bad}")


def verify(out, psid, info, frames, steps, *, users):
    """Verify a default song over the requested calls, including its init writes."""
    song = sidtrace.default_song(psid)
    ref, io, _, mask = eventlog.reference(
        psid,
        frames,
        song,
        eventlog.song_mask(psid, info["starts"]),
        info.get("overruns", ()),
    )
    (before, after), sites, outputs = _native(out, psid, info, mask, (song, frames, io))
    compare_events(before, after, ref)
    play = after[after["frame"] > 0]
    reads = owners(play[play["kind"] == eventlog.READ], sites, steps, users)
    writes = owners(play[play["kind"] == eventlog.SIDW], outputs, steps)
    _check_prg(out, psid, frames, song, ref)
    return {
        "frames": frames,
        "reads": reads,
        "writes": writes,
        "sid_writes": sum(map(len, ref)),
    }
