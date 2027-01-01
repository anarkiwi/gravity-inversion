"""Trace SID register writes of a PSID or C64 PRG on pysidtracker's C64 and compare them."""

import argparse
import json
import pathlib
import sys

import numpy as np
from deity_informant_evidence.components import MAX_CYCLES
from deity_informant_evidence.coverage.elf import load_elf
from jennings.acme import read_symbol_list
from jennings.devices.mpu6502 import Breakpoints, Remap
from deity_informant_analysis import masks
from deity_informant_6502.isa import OPCODES
from jennings_handler.psid import (
    MODEL_FLAGS,
    against,
    boot,
    boot_ram,
    default_song,
    header_model,
    machine,
    patched,
    init_entry,
    play_entry,
    played,
    psid_parts,
    song_calls,
    songs,
    trace_psid,
)
from pysidtracker.emu import SidWriteLog
from pysidtracker.reglog import first_divergence
from tqdm import tqdm
from vagrant_moses import memmap as mm

from sidlifter import interrupt_play
from sidlifter.answers import Answers

__all__ = [
    "MODEL_FLAGS",
    "against",
    "boot",
    "boot_ram",
    "default_song",
    "header_model",
    "machine",
    "patched",
    "init_entry",
    "play_entry",
    "played",
    "psid_parts",
    "song_calls",
    "songs",
    "trace_psid",
    "compare",
    "effects",
    "hidden",
    "loop_frame",
    "orbit_spans",
    "overrun_remap",
    "overrun_sources",
    "overrun_zeros",
    "own_block",
    "read_sites",
    "read_song_data",
    "reference",
    "trace_prg",
]
#: The (zp,X) and (zp),Y opcodes: the overrun rule reads their pointer bytes as they are.
POINTER_OPCODES = [op for op, (_, mode) in OPCODES.items() if mode in ("indx", "indy")]
#: The I/O page: SID writes are logged there, and the overrun rule leaves it to the machine.
IO = range(mm.IO_BASE, mm.IO_LAST + 1)


def orbit_spans(volatile):
    """``(keep, volatile)`` of deity_informant_evidence's ``MPU.orbit`` for the state every byte
    outside the
    spans `volatile` (``[(lo, hi)]``, ``hi`` exclusive): each the runs of its mask as
    ``range`` objects."""
    vol = masks.mask(volatile, size=65536)
    return tuple(
        [range(lo, lo + n) for lo, n in masks.runs(bits)] for bits in (~vol, vol)
    )


def overrun_zeros(site):
    """int64 [65536]: per address, what a data access by the instruction of overrun `site`
    (deity-informant's `info["overruns"]`: `pc`, its accesses' address hull `addr`, the
    object's runs `ok`, inclusive, ascending) there reads under the plain overrun rule: -1
    the address as it stands (inside `ok` or outside `addr`), -2 zero."""
    out = np.full(0x10000, -1, np.int64)
    out[site["addr"][0] : site["addr"][1] + 1] = -2
    for lo, hi in site["ok"]:
        out[lo : hi + 1] = -1
    return out


def overrun_sources(site):
    """int64 [65536]: per address, what a data access by the instruction of overrun `site`
    there reads: :func:`overrun_zeros` with I/O read as it stands, else the address it reads
    instead. With `last`, a read outside `ok` reads the last valid entry: `last` an address,
    or per run of `ok` a (first, stride) pair, the run's last record, which a read past the
    nearest run below it repeats."""
    out = overrun_zeros(site)
    out[IO.start : IO.stop] = -1
    last = site.get("last")
    at = np.flatnonzero(out == -2)
    if last is None or not at.size:
        return out
    if isinstance(last, int):
        out[at] = last
        return out
    first, step = np.array(last, np.int64).reshape(-1, 2).T
    ends = np.array([hi for _, hi in site["ok"]], np.int64)
    i = np.maximum(np.searchsorted(ends, at) - 1, 0)
    out[at] = first[i] + (at - first[i]) % step[i]
    return out


def overrun_remap(sites):
    """jennings' Remap of the translation's overrun rule: a data access by the instruction
    of a site to an address of its `addr` outside its `ok` reads what :func:`overrun_sources`
    gives (0, or with `last` the last valid entry) and writes nothing; an indirect
    instruction's pointer bytes read as they are. None without sites."""
    at = {s["pc"]: overrun_sources(s) for s in sites}
    at = {pc: v.astype(np.int32) for pc, v in at.items() if (v != -1).any()}
    return Remap(at, POINTER_OPCODES) if at else None


def trace_prg(  # pylint: disable=too-many-arguments
    prg,
    frames,
    song=0,
    *,
    poke=None,
    sid_model="6581",
    watch=None,
    on_watch=None,
    observe=None,
    max_cycles=MAX_CYCLES,
):
    """SID writes of a C build: frame n holds the writes after its n-th frame_wait.

    `prg` links sidlifter/c64/driver.c, with symbols in `prg`.elf; the harness sets
    song_number on entry to main and returns from each frame_wait at once.
    `watch` is a function of the symbol table giving addresses whose writes are
    passed to on_watch(frame, addr, value). `observe(mpu, syms, log)` is called once the
    machine is wired, before the C runtime starts; len(log.calls) is 0 until init.
    `max_cycles` bounds each call."""
    _, syms = load_elf(f"{prg}.elf")
    with open(prg, "rb") as f:
        data = f.read()
    mem, mpu = machine(data[0] | data[1] << 8, data[2:], poke, sid_model)
    log = SidWriteLog(mpu, detail=False)
    if watch:
        mem.subscribe_to_write(
            watch(syms), lambda addr, value: on_watch(len(log.calls) - 1, addr, value)
        )
    if observe:
        observe(mpu, syms, log)
    mpu.pc = syms["_start"]
    assert (
        mpu.run_until(max_cycles=MAX_CYCLES, breaks=Breakpoints([syms["main"]])) == "pc"
    )
    mem[syms["song_number"]] = song

    frame_wait = Breakpoints([syms["frame_wait"]])

    def to_wait():
        reason = mpu.run_until(max_cycles=max_cycles, breaks=frame_wait)
        if reason != "pc":
            trap = syms.get("cgen_trap")
            k = "" if trap is None else f" (trap {mem[trap] | mem[trap + 1] << 8})"
            raise AssertionError(f"call {len(log.calls)}: {reason} at ${mpu.pc:04x}{k}")

    log.start()
    to_wait()
    for _ in tqdm(range(frames), desc="prg", unit="frame"):
        log.start()
        lo, hi = mem[0x100 + (mpu.sp + 1) % 256], mem[0x100 + (mpu.sp + 2) % 256]
        mpu.sp = (mpu.sp + 2) & 0xFF
        mpu.pc = (lo | hi << 8) + 1
        to_wait()
    return log.calls


def loop_frame(psid, posoff, limit):
    """First frame by which every voice has wrapped its track list (posoff:=0)."""
    wrapped = {}

    def on_watch(frame, addr, value):
        if frame > 1 and value == 0:
            wrapped.setdefault(addr, frame)

    trace_psid(psid, limit, list(range(posoff, posoff + 3)), on_watch)
    assert len(wrapped) == 3, "tune did not loop within limit"
    return max(wrapped.values())


def read_dropped(path):
    """The instructions whose reads the translation of the reads.json at `path` does not make;
    none without a path."""
    if not path:
        return ()
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))["dropped"]


def read_sites(path):
    """The overrun sites (deity-informant's `info["overruns"]`) of a translation's JSON at
    `path` (`make`'s `build/gen/overruns.json`); none without a path."""
    if not path:
        return ()
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def effects(data, frames, sites, song=None):
    """{pc: (first frame, accesses, addresses)} of the overrun `sites` that take effect when
    `data` plays with no overrun rule: an access by a site's instruction to an address
    :func:`overrun_sources` redirects, an indirect instruction's pointer bytes aside;
    `addresses` a per-address bool mask of those it took. Init is the first frame, each play
    call the next.
    """
    image = boot_ram(data)
    row = np.zeros(0x10000, np.intp)
    hit = np.zeros((len(sites) + 1, 0x10000), bool)
    for i, s in enumerate(sites, 1):
        t = overrun_sources(s) != -1
        if image[s["pc"]] in POINTER_OPCODES:
            zp = image[s["pc"] + 1]
            t[[zp, (zp + 1) & 0xFF]] = False
        if t.any():
            row[s["pc"]] = i
            hit[i] = t
    got = {}

    def note(frame, log):
        k = np.asarray(log)
        pc, addr = k >> 17, k & 0xFFFF
        lost = hit[row[pc], addr]
        if not lost.any():
            return
        pc, addr = pc[lost], addr[lost]
        for p in np.unique(pc).tolist():
            at = addr[pc == p]
            if p not in got:
                got[p] = frame, 0, np.zeros(0x10000, bool)
            first, count, mask = got[p]
            mask[at] = True
            got[p] = first, count + int(at.size), mask

    def run_init(mpu, _mem, init, a, max_cycles):
        note(0, mpu.run_to_rts_accesses(init, a, max_cycles)[1])

    mpu, _, play = boot(data, song, run_init=run_init)
    for frame in tqdm(range(1, frames + 1), desc="overrun effects", unit="frame"):
        note(frame, mpu.run_to_rts_accesses(play, 0, MAX_CYCLES)[1])
    return got


def read_song_data(path):
    """Per-address bool mask of a lift's song data (`info["song_data"]`: the bytes play reads,
    minus those it may write, minus its instructions', as inclusive runs), or None when the
    file holds none or there is no path."""
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        runs = json.load(f)
    if runs is None:
        return None
    out = np.zeros(0x10000, bool)
    for lo, hi in runs:
        out[lo : hi + 1] = True
    return out


def own_block(site, song_data):
    """Per-address bool mask of the data blocks (maximal runs of `song_data`) holding any byte of
    `site`'s object."""
    edges = np.flatnonzero(
        np.diff(np.concatenate(([0], song_data.astype(np.int8), [0])))
    )
    out = np.zeros(0x10000, bool)
    for lo, hi in zip(edges[::2], edges[1::2]):
        if any(a <= hi - 1 and lo <= b for a, b in site["ok"]):
            out[lo:hi] = True
    return out


def hidden(sites, found, song_data):
    """The sites of `found` (:func:`effects`) whose rule replaces a read of their own data
    block (:func:`own_block`), each ``(site, first frame, accesses, bytes)``: an extent ending
    inside the block it starts in. A rule past the block, in place of code, state play writes,
    I/O or another block beyond them, is the tune never stopping. Without `song_data` every
    site of `found` is one."""
    by_pc = {s["pc"]: s for s in sites}
    out = []
    for pc, (first, count, mask) in sorted(found.items()):
        site = by_pc[pc]
        lost = mask if song_data is None else mask & own_block(site, song_data)
        if lost.any():
            out.append((site, first, count, np.flatnonzero(lost)))
    return out


def reference(data, frames, sites=(), **kw):
    """:func:`trace_psid` of `data` under the overrun rule of `sites` (:func:`overrun_remap`):
    what a translation lifted under them is judged against. A tune its interrupts
    play (:func:`played`) is traced on the machine they run on (:func:`interrupt_play.trace`).
    """
    if not played(bytes(data)):
        song = kw.pop("song", None)
        song = default_song(data) if song is None else song
        return interrupt_play.trace(data, frames, song, **kw)
    return trace_psid(data, frames, remap=overrun_remap(sites), **kw)


def compare(
    psid, prg, frames, song, sites=(), seed=0, dropped=()
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    """(frames, accesses, first mismatch or None) of one subtune, the C build on the PSID's
    SID model; the reference under the overrun rule of `sites` (:func:`reference`). Both read
    the devices' same answers (:class:`answers.Answers` of `seed`), their reads of voice 3's
    oscillator and envelope compared in order with their SID writes but for those the original's
    instructions `dropped` make. A tune played from its interrupts has its writes compared
    alone, its reference the machine itself.
    """
    model = header_model(psid)
    if not played(bytes(psid)):
        ref = reference(psid, frames, sites, song=song)
        got = trace_prg(prg, frames, song, sid_model=model)
    else:
        one, two = Answers(seed, dropped), Answers(seed)
        reference(psid, frames, sites, song=song, observe=one)
        trace_prg(prg, frames, song, sid_model=model, observe=two)
        ref, got = one.accesses(frames + 1), two.accesses(frames + 1)
    return frames, sum(map(len, ref)), first_divergence(ref, got)


def report_hidden(psid, frames, sites, song, song_data):
    """Print each site of `sites` whose rule replaces song data on the original's `song`
    (:func:`hidden`) as an `OVERRUN` line; their count."""
    found = hidden(sites, effects(psid, frames, sites, song), song_data)
    for site, first, count, lost in found:
        ok = ",".join(f"${lo:04X}-${hi:04X}" for lo, hi in site["ok"])
        print(
            f"song {song} OVERRUN ${site['pc']:04X} (object {ok}) replaces its block's data "
            f"${lost[0]:04X}-${lost[-1]:04X} on the original from frame {first}, "
            f"{count} accesses"
        )
    return len(found)


def main(argv=None):
    """Compare a C build's SID writes against a reference PSID, per subtune."""
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("psid")
    ap.add_argument("prg", help="C build, with symbols in PRG.elf")
    ap.add_argument(
        "--songs", help="1-based subtunes: all, or e.g. 1,3-5 (default: start song)"
    )
    end = ap.add_mutually_exclusive_group(required=True)
    end.add_argument("--frames", type=int, help="compare this many frames")
    end.add_argument(
        "--hvsc", help="HVSC root (DOCUMENTS/Songlengths.md5): song lengths"
    )
    end.add_argument(
        "--wrap",
        nargs=2,
        metavar=("LABELS", "LABEL"),
        help="compare until every byte of LABEL[0..2] in an ACME label dump is reset",
    )
    ap.add_argument("--limit", type=int, default=50_000)
    ap.add_argument(
        "--times", type=int, default=1, help="compare this multiple of the length"
    )
    ap.add_argument(
        "--overruns",
        help="the translation's overrun sites (JSON): the reference reads past them as the "
        "translation does",
    )
    ap.add_argument(
        "--song-data",
        help="the lift's song data (JSON runs, `info['song_data']`): a site of --overruns whose "
        "rule replaces a read of it on the original fails",
    )
    ap.add_argument(
        "--reads",
        help="the reads of the original the translation does not make (JSON, `info['reads']`)",
    )
    ap.add_argument(
        "--song-prg",
        nargs=2,
        action="append",
        default=[],
        metavar=("SONG", "PRG"),
        help="0-based SONG's own C build in place of prg (a song built with its own header)",
    )
    ap.add_argument(
        "--song-lift",
        nargs=2,
        action="append",
        default=[],
        metavar=("SONG", "DIR"),
        help="0-based SONG's own lift (a song of another player): the overruns.json and "
        "song_data.json of DIR in place of --overruns and --song-data, its reads.json of --reads",
    )
    args = ap.parse_args(argv)
    prgs = {int(k): path for k, path in args.song_prg}
    with open(args.psid, "rb") as f:
        psid = f.read()
    lifted = {int(k): pathlib.Path(d) for k, d in args.song_lift}
    picked = songs(args.songs, psid) if args.songs else [default_song(psid)]
    failed = 0
    for song in picked:
        own = lifted.get(song)
        sites = read_sites(own / "overruns.json" if own else args.overruns)
        song_data = read_song_data(own / "song_data.json" if own else args.song_data)
        frames = args.frames
        if args.hvsc:
            frames = song_calls(psid, song, args.hvsc)
        elif args.wrap:
            with open(args.wrap[0], encoding="ascii") as f:
                addr = read_symbol_list(f.read())[args.wrap[1]]
            frames = loop_frame(psid, addr, args.limit)
        frames, writes, bad = compare(
            psid,
            prgs.get(song, args.prg),
            args.times * frames,
            song,
            sites,
            dropped=read_dropped(own / "reads.json" if own else args.reads),
        )
        if bad:
            failed += 1
            print(
                f"song {song} MISMATCH frame {bad[0]} write {bad[1]}: ref {bad[2]} got {bad[3]}"
            )
        else:
            print(f"song {song} OK: {frames} frames, {writes} SID accesses identical")
        if sites:
            failed += report_hidden(psid, frames, sites, song, song_data)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
