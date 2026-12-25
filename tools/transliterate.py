"""Translate a SID player into C, using a timed machine for interrupt-driven tunes.

Writes the player as deity-informant's translation units (the state's, each entry's, the
shared functions') and the C64 host (`tune_init`/`tune_play` for c64/driver.c) as its own unit
into OUT_DIR, with the song data in the header. Init runs once per song on sidtrace's C64
(`c64_init`, `song_states`) and is not translated: play is lifted once from every state it
leaves, with play's run facts from those states certified (`play_facts`, over the calls
`play_scope` holds) as the lift's proof, into one set of units, a header per song and a
prologue (`cgen_init`) replaying init's I/O; each song builds with its own header (`song_build`).
"""

import argparse
import functools
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
from dataclasses import replace
from tempfile import TemporaryDirectory

from awhbitahl import provenance, runfacts, synth
from darc_cyty import cells
from deity_informant import cgen
import numpy as np
import reading
from pysidtracker.emu import observe_data_access, sync_ram, wire_mpu
from pysidtracker.psid import psid_play_p
from pypsid import parse_sid_header
from levytayshun.cgen import ENTRIES, HOST_REPLAYED, SENSITIVE, TRAP
from levytayshun.devices import MODEL
from vagrant_moses.memmap import VOLATILE

import interrupt_lift
import interrupt_play
import runscope
from sidtrace import (
    MAX_CYCLES,
    boot_ram,
    default_song,
    header_model,
    overrun_remap,
    psid_parts,
)

DRIVER = pathlib.Path(__file__).resolve().parent.parent / "c64"
#: deity-informant's overrun rule, as `cgen` takes it (`info["overruns"]` are the sites the rule
#: bounds, which `tools/sidtrace.py` applies to the reference).
OVERRUN = "trap"
#: The write bit of a key of jennings' access log (``pc << 17 | write << 16 | addr``).
STORE = np.uint64(1 << 16)
#: The stack page.
STACK = range(0x100, 0x200)
#: The prototypes of the entries the host calls: init replayed, play called with ``A = 0``.
PROTOS = f"void {ENTRIES[0]}(void);\nvoid {ENTRIES[1]}(uint8_t a{{status}});\n"


def c64_init(mem, pc, a, sid_model="6581", trace=None):
    """Init machine: init at ``pc`` with ``A = a`` on sidtrace's C64 (its `sid_model`
    SID answers hardware probes), ``mem`` left as init leaves it; (volatile writes, addresses
    stored), from the core's access log, which with its instruction starts `trace` (a list)
    gets as ``(pcs, access keys)``; only volatile and stack page writes reach Python."""
    io, stored = [], set()

    def on_write(addr, value):
        if STACK.start <= addr < STACK.stop:
            stored.add(addr)
        else:
            io.append((addr, value))

    mpu, _ = wire_mpu(mem, sid_model=sid_model)
    writes = [STACK, *(range(lo, hi) for lo, hi in VOLATILE)]
    observe_data_access(mpu, on_write=on_write, writes=writes)
    ran, log = mpu.run_to_rts_accesses(pc, a, MAX_CYCLES)
    sync_ram(mpu)
    log = np.asarray(log, np.uint64)
    if trace is not None:
        trace.append((np.asarray(ran.pc, np.int64), log.astype(np.int64)))
    return io, stored | set((log[log & STORE != 0] & 0xFFFF).tolist())


def song_states(psid, songs=None, trace=None):
    """The :class:`~awhbitahl.provenance.State` init leaves on sidtrace's C64
    (`c64_init` on the header's SID model) for each of 0-based `songs` (default every song of
    `psid`) from its boot RAM, labelled by song; `trace` as `c64_init`'s, one entry per
    distinct song, ascending."""
    _, init, _, _ = psid_parts(psid)
    songs = range(parse_sid_header(psid).songs) if songs is None else songs
    if not songs:
        return []
    machine = functools.partial(c64_init, sid_model=header_model(psid), trace=trace)
    got = provenance.starts(bytes(boot_ram(psid)), init, VOLATILE, songs, machine)
    by = {s.label: s for s in got}
    return [by[song] for song in songs]


def play_facts(states, play, scope):
    """The certified run facts (:func:`awhbitahl.runfacts.certify`) of `play` called from
    each of `states` over `scope` (a :class:`runscope.Held`: `play_scope`);
    :class:`awhbitahl.runfacts.Unproven` where they are refused."""
    return runscope.certify([s.memory for s in states], play, VOLATILE, scope)


def called(psid, got, scope):
    """``(start states, scope held, certified facts)`` of the players `got` a tune without a
    play address runs from its interrupts (:mod:`interrupt_play`); the facts None where there
    are none or they are refused."""
    if got:
        states, held = interrupt_play.states(got), interrupt_play.scope(
            psid, got, scope
        )
        try:
            interrupt_play.check(psid, got, held)
            entry = got[states[0].label].entry
            return states, held, play_facts(states, entry, held)
        except runfacts.Unproven as error:
            print(f"interrupt player refused: {error}", file=sys.stderr)
    return None, None, None


def _source(psid, variants, label):
    """PSID bytes and zero-based song of a lifted state's label."""
    return (variants[label[0]], label[1]) if isinstance(label, tuple) else (psid, label)


def play_header(info, psid, variants=()):
    """Set each song's driver status in its header and return the start song's."""
    for label, text in info["headers"].items():
        raw, song = _source(psid, variants, label)
        if parse_sid_header(raw).play_address:
            p = psid_play_p(raw, song)
        else:
            p = interrupt_play.found(raw, song).registers[3]
        info["headers"][label] = text + f"\n#define CGEN_PLAY_P {p}\n"
    return info["headers"][default_song(psid)]


def play_scope(states, psid, variants=(), scope=None):
    """The :class:`runscope.Held` of `scope` (a :class:`runscope.Asked`, None the default)
    for `states` (`song_states` of `psid`, a state labelled ``(i, song)`` the `i`-th of
    `variants`')."""
    of = [_source(psid, variants, s.label) for s in states]
    return runscope.held(scope, of)


def distinct(states, scope):
    """(the distinct images of `states`, ascending; `scope`, a :class:`runscope.Held` of
    `states`, over them: an image several states share held over the most calls of them).
    """
    most = {}
    for s, n in zip(states, scope.calls or [None] * len(states)):
        most[s.memory] = n if n is None else max(n, most.get(s.memory, 0))
    images = sorted(most)
    return images, scope.over(most[m] for m in images)


def play_synthetic(states, play, facts, keep=None, synthetic=True):
    """The synthetic facts (:func:`awhbitahl.synth.synth`) of `play`'s frontier over the song
    set `states` with their certified `facts`, as a function of the song set's table layout
    (a :class:`darc_cyty.extents.Layout`, or None): its objects, dispatch tables and tables
    bound the synthesized states (:func:`darc_cyty.cells.synth_bounds`). `keep` (a dict)
    gets the `layout`, the `bounds` and the result as `synth`: None where not `synthetic`.
    """

    def run(layout):
        bounds = {} if layout is None else cells.synth_bounds(layout)
        got = None
        if synthetic:
            got = synth.synth(states, play, VOLATILE, facts, quiet=True, **bounds)
        if keep is not None:
            keep.update(layout=layout, bounds=bounds, synth=got)
        return got

    return run


#: ``--tables``' value for no table detection (darc-cyty's ``extents.NONE``).
NO_TABLES = "none"


def tables_arg(value):
    """``--tables`` `value` as `transliterate`'s `tables`: ``detected`` (or None) the tables
    darc-cyty detects, ``none`` no table detection, else the path of a declared layout's
    JSON (darc-cyty docs/extents.md, *Declared tables*; ``tools/tabletruth.py
    export``)."""
    if value in (None, "detected"):
        return None
    if value == NO_TABLES:
        return NO_TABLES
    return json.loads(pathlib.Path(value).read_text(encoding="utf-8"))


def transliterate(  # pylint: disable=too-many-arguments,too-many-locals
    psid,
    header,
    lines=False,
    split=False,
    tables=None,
    *,
    compact=False,
    variants=(),
    synthetic=True,
    info_path=None,
    keep=None,
    scope=None,
):
    """(c, h, info) of `psid` lifted once from every song's start state (`song_states`) on
    its boot RAM, with play's certified run facts from them (`play_facts`); the C includes
    `header`, `h` the start song's (each song's in ``info["headers"]`` by its 0-based
    number); `lines`: with deity-informant's `#line` markers (docs/sizes.md, *Byte
    ownership*); `compact` retains byte operations for C64 builds; `split`: `c` the
    translation units `{file: text}` with the host's
    (:func:`host_unit`), else one text; `tables` the proof's table layout (`tables_arg`:
    None detected, ``none`` or a declared layout); `variants` PSIDs of the same player with
    other song data, their songs' start states in the song set too, each song's header by
    ``(i, song)`` for the `i`-th variant; `synthetic` joins play's synthetic facts
    (`play_synthetic`) for the code's paths, folding the sides they find unreachable
    (`False`: the song set's facts alone); `info_path`: where the lift writes its info as
    JSON, its construct records beside it (deity-informant docs/folds.md); `keep` (a dict)
    gets the stages' products: `states`, `facts`, and `play_synthetic`'s; `scope` (a
    :class:`runscope.Asked`, None the default) the calls the facts hold over, the scope
    held in ``info["scope"]``.
    """
    head = parse_sid_header(psid)
    start = default_song(psid)
    load, _, play, image = psid_parts(psid)
    got, facts, ram, loaded = None, None, boot_ram(psid), (load, load + len(image))
    if not head.play_address:
        if head.is_basic or variants or tables is not None or lines:
            raise ValueError(
                "machine-code SID required without variants, tables or line directives"
            )
        timed = functools.partial(
            interrupt_lift.translate,
            *(psid, header, split, scope, keep),
            info_path=info_path,
        )
        got = interrupt_play.players(psid)
        states, held, facts = called(psid, got, scope)
        if facts is None:
            return timed()
        play = got[start].entry
        synthetic = False
        ram, loaded = states[0].memory, interrupt_play.program(facts, states)
    else:
        states = song_states(psid)
        states.sort(key=lambda s: s.label != start)
    for i, v in enumerate(variants):
        states += [replace(s, label=(i, s.label)) for s in song_states(v)]
        loaded = load, max(loaded[1], load + len(psid_parts(v)[3]))
    if facts is None:
        held = play_scope(states, psid, variants, scope)
        facts = play_facts(states, play, held)
    if keep is None:
        paths = play_synthetic(states, play, facts) if synthetic else None
    else:
        keep.update(states=states, facts=facts, scope=held)
        paths = play_synthetic(states, play, facts, keep, synthetic)
    c, h, info = cgen.translate(
        ram,
        [(play, ENTRIES[1])],
        VOLATILE,
        SENSITIVE,
        loaded=loaded,
        header=header,
        states=states,
        prologue=ENTRIES[0],
        devices=MODEL,
        lines=lines,
        split=split,
        compact=compact,
        overrun=OVERRUN,
        proof=facts,
        synthetic=paths,
        **({} if tables is None else {"tables": tables}),
        **({} if info_path is None else {"info_path": info_path}),
    )
    if got and info["unbounded"]:
        print(
            "interrupt player refused: its lift has unbounded accesses", file=sys.stderr
        )
        return timed()
    if got and not interrupt_play.same(
        psid, got, held, overrun_remap(info["overruns"])
    ):
        print("interrupt player refused: its overrun rule changes it", file=sys.stderr)
        return timed()
    info["scope"] = held.json()
    status = ENTRIES[1] in info.get("status", ())
    if status:
        h = play_header(info, psid, variants)
    if split:
        return {**c, f"{stem(header)}_host.c": host_unit(header, status)}, h, info
    return c + HOST_REPLAYED, h, info


def song_build(root, psid, song):
    """The build directory of 0-based `song` of `psid` in a tune's build directory `root`:
    `root` itself for the PSID's start song, else root/song<song>."""
    root = pathlib.Path(root)
    return root if song == default_song(psid) else root / f"song{song}"


def stem(header):
    """The name the units of a translation including `header` share."""
    return pathlib.PurePath(header).stem


def host_unit(header, status=False):
    """levytayshun's C64 host replaying init (`tune_init` ignores its song: each song builds
    with its own header) as a translation unit: the entries' prototypes before it."""
    protos = PROTOS.format(status=", uint8_t p" if status else "")
    return f'#include "{header}"\n{protos}{HOST_REPLAYED}'


def write(out_dir, c, h, header, *, annotate=True):
    """The C paths of translation `c` (units `{file: text}`, or one text as <stem>.c) written
    into out_dir with its `header` text `h`."""
    out = pathlib.Path(out_dir)
    (out / header).write_text(h, encoding="utf-8")
    units = {f"{stem(header)}.c": c} if isinstance(c, str) else c
    for name, text in units.items():
        (out / name).write_text(text, encoding="utf-8")
    play = out / f"{stem(header)}_play.c"
    if annotate and play.name in units:
        state = out / f"{stem(header)}_state.c"
        reading.emit(play, state if state.name in units else None)
    return [out / name for name in units]


def trap_source(out_dir):
    """levytayshun's C64 `trap`, written as out_dir/cgen_trap.c: its own translation unit."""
    path = pathlib.Path(out_dir) / "cgen_trap.c"
    path.write_text(TRAP, encoding="utf-8")
    return path


#: A ``static const`` table deity-informant names by the address of its first byte, and its data.
TABLE = re.compile(r"\btable_[0-9a-f]{4}(?:_[0-9a-f]{4})?\b(\[\] = \{[^}]*\})?")


def code(c):
    """The code of generated C `c` (a text, or units by name): its constant tables renamed in
    order of first use and their data elided, what a lift of the same program from data at
    other addresses keeps (the tables' names carry their addresses, their data the data's
    pointers)."""
    text = "".join(c[k] for k in sorted(c)) if isinstance(c, dict) else c
    names = {}

    def sub(m):
        name = m[0][: len(m[0]) - len(m[1] or "")]
        return names.setdefault(name, f"table{len(names)}") + (
            "[] = {}" if m[1] else ""
        )

    return TABLE.sub(sub, text)


def compiler_inputs(psid, header, song, variants):
    """Compact split units and the selected header, scoped to one installed lifter."""
    directory = os.getenv("GI_LIFT_CACHE")
    if directory:
        variants = tuple(variants)
        sources = [hashlib.sha256(data).hexdigest() for data in (psid, *variants)]
        key = hashlib.sha256(json.dumps([sources, header, song]).encode())
        path = pathlib.Path(directory) / f"{key.hexdigest()}.json"
        if path.is_file():
            c, h = json.loads(path.read_bytes())
            if any(pathlib.Path(name).name != name for name in c):
                raise ValueError("invalid cached translation unit")
            return c, h
    c, h, info = transliterate(
        psid, header, compact=True, split=True, variants=variants
    )
    if song is not None:
        h = info["headers"][song]
    if directory:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as tmp:
            staged = pathlib.Path(tmp) / path.name
            staged.write_text(json.dumps([c, h]), encoding="utf-8")
            staged.replace(path)
    return c, h


def build(  # pylint: disable=too-many-arguments
    psid, out_dir, name="gen", flags=(), song=None, *, variants=()
):
    """(PRG path, units, h) of the C generated from `psid` as translation units of out_dir/name.h,
    `song`'s header (default the start song's; ``(i, song)`` a song of the `i`-th of
    `variants`, as `transliterate` takes them), built for the C64 by `compile_prg`.
    """
    if not parse_sid_header(psid).play_address:
        raise ValueError("use the native interrupt translation for a SID without play")
    c, h = compiler_inputs(psid, f"{name}.h", song, variants)
    paths = write(out_dir, c, h, f"{name}.h", annotate=False)
    return compile_prg(paths, name, flags), c, h


#: $CC flags of a unit's bitcode left for the whole program's optimization (`-Os` kept).
UNIT = ("-flto", "-Xclang", "-disable-llvm-passes", "-c")
#: $CC flags linking units' bitcode into one module, unoptimized.
MERGE = ("-flto", "-r", "-nostdlib", "-Wl,--lto-O0,--lto-emit-llvm")


def compile_prg(units, name="gen", flags=()):
    """name.prg beside `units` (C paths) built by $CC (default mos-c64-clang) with cgen_trap.c
    and c64/driver.c from the units' bitcode linked into one module (name.bc), optimized as one
    file is; symbols in PRG.elf."""
    out = pathlib.Path(units[0]).parent
    prg, module = out / f"{name}.prg", out / f"{name}.bc"
    cc = [
        os.environ.get("CC", "mos-c64-clang"),
        "-Os",
        *flags,
        f"-I{out}",
        f"-I{DRIVER}",
    ]
    bcs = [f"{u}.bc" for u in units]
    for unit, bc in zip(units, bcs):
        subprocess.run([*cc, *UNIT, "-o", bc, unit], check=True)
    subprocess.run([cc[0], *MERGE, "-o", module, *bcs], check=True)
    subprocess.run(
        [*cc, "-o", prg, module, trap_source(out), DRIVER / "driver.c"], check=True
    )
    return prg


def song_builds(root, psid, c, info, header, *, annotate=True):
    """Each song but the start song of `psid` written into its `song_build` of `root` as
    gen/: the units `c` with its own header from ``info["headers"]``; `root`/songs lists
    those songs, one per line. The songs' units paths."""
    others = [k for k in info["headers"] if k != default_song(psid)]
    out = []
    for k in others:
        gen = song_build(root, psid, k) / "gen"
        gen.mkdir(parents=True, exist_ok=True)
        paths = write(gen, c, info["headers"][k], header, annotate=annotate)
        (gen / "units").write_text("".join(f"{p}\n" for p in paths), encoding="utf-8")
        out.append(paths)
    pathlib.Path(root, "songs").write_text(
        "".join(f"{k}\n" for k in others), encoding="utf-8"
    )
    return out


def main(argv=None):
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("psid")
    ap.add_argument(
        "--verify-interrupts",
        action="store_true",
        help="compile timed C and compare each song on the native C64",
    )
    ap.add_argument(
        "out", help="the start song's output directory (cgen_trap.c in it too)"
    )
    ap.add_argument("--header", required=True, help="the units' header name")
    ap.add_argument("--list", help="write the units' paths, one per line, to this file")
    ap.add_argument("--overruns", help="write info['overruns'] as JSON to this file")
    ap.add_argument(
        "--song-data",
        help="write info['song_data'] (null where the lifter has none) here",
    )
    ap.add_argument(
        "--tables",
        type=tables_arg,
        help="the table layout: detected (default), none, or a declared layout's JSON path",
    )
    ap.add_argument(
        "--song-builds",
        help="the tune's build directory: each other song's units and header in its "
        "song_build/gen, those songs listed in its `songs`",
    )
    ap.add_argument(
        "--no-reading",
        action="store_true",
        help="omit annotated copies for compiler-only builds",
    )
    runscope.arguments(ap)
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    psid = pathlib.Path(args.psid).read_bytes()
    scope = runscope.asked(args)
    if not parse_sid_header(psid).play_address and not scope.hvsc:
        root = next(
            (
                p
                for p in pathlib.Path(args.psid).resolve().parents
                if (p / runscope.LISTED).is_file()
            ),
            None,
        )
        scope = replace(scope, hvsc=root)
    c, h, info = transliterate(
        psid,
        args.header,
        compact=True,
        split=True,
        tables=args.tables,
        scope=scope,
    )
    paths = write(out, c, h, args.header, annotate=not args.no_reading)
    if "cycles" in info:
        (out / "interrupts.json").write_text(
            json.dumps({"cycles": info["cycles"], "scope": info["scope"]}),
            encoding="utf8",
        )
        if args.verify_interrupts:
            counts = interrupt_lift.verify(psid, paths, info, out / "interrupts.so")
            for song, n in counts.items():
                print(f"song {song}: {n} timed SID writes matched")
    elif args.verify_interrupts:
        ap.error("--verify-interrupts needs an interrupt-driven SID")
    else:
        trap_source(out)
    if args.song_builds:
        song_builds(
            args.song_builds, psid, c, info, args.header, annotate=not args.no_reading
        )
    if args.list:
        pathlib.Path(args.list).write_text(
            "".join(f"{p}\n" for p in paths), encoding="utf-8"
        )
    if args.overruns:
        pathlib.Path(args.overruns).write_text(
            json.dumps(info["overruns"]), encoding="utf-8"
        )
    if args.song_data:
        pathlib.Path(args.song_data).write_text(
            json.dumps(info.get("song_data")), encoding="utf-8"
        )
    times = " ".join(f"{k} {v:.2f}s" for k, v in info["times"].items())
    size = sum(len(t) for t in c.values())
    print(
        f"{out}: {len(c)} units, {size} B, {len(info['traps'])} traps, "
        f"{len(info['headers'])} songs; scope {runscope.spell(info['scope'])}; {times}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
