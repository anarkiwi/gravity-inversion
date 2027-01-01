"""Source readers of the curated tunes' true tables (``sidlifter/tabletruth.py``).

Each reader turns a PSID into a truth record in ``sidlifter/gtruth.py``'s region schema, from the
tables a tracker library places for it; docs/validation.md lists the fields they add.
"""

import functools
import os
import pathlib
import sys

from retrochipmap import c64
from tqdm import tqdm

from sidlifter.constructs import OPCODE, ROOT
from sidlifter.gtruth import parallel
from sidlifter.vtools import sid_body

# pylint: disable=import-outside-toplevel,protected-access


def region(labels, addr, count, kind="bytes", stride=1, **extra):
    """A table of ``count`` entries of ``stride`` bytes at ``addr``."""
    labels = [labels] if isinstance(labels, str) else list(labels)
    out = {"labels": labels, "addr": addr, "size": count * stride, "kind": kind}
    out["count"] = count
    if kind == "records":
        out["stride"] = stride
    return out | extra


def records(labels, fields, stride, count, **extra):
    """``count`` interleaved records of ``stride`` bytes, the first record's fields at
    ``{name: address}``; the table ends at the last record's last field."""
    base = min(fields.values())
    offs = sorted((a - base, n) for n, a in fields.items())
    return {
        "labels": [labels] if isinstance(labels, str) else list(labels),
        "addr": base,
        "size": (count - 1) * stride + offs[-1][0] + 1,
        "kind": "records",
        "count": count,
        "stride": stride,
        "fields": [{"labels": [n], "offset": o} for o, n in offs],
    } | extra


def addr_table(labels, lo, hi, targets, **extra):
    """A split pointer table: low bytes at ``lo``, high bytes at ``hi``."""
    n = len(targets)
    return {
        "labels": [labels],
        "addr": lo,
        "size": n,
        "kind": "addr_table",
        "count": n,
        "hi": hi,
        "hi_labels": [labels],
        "targets": list(targets),
    } | extra


def stream(labels, bodies, pointers, source):
    """The bodies ``[(start, end)]`` play reads through zero-page pointers loaded from the
    tables at ``pointers``, as one region."""
    lo = min(a for a, _ in bodies)
    return {
        "labels": [labels],
        "addr": lo,
        "size": max(e for _, e in bodies) - lo,
        "kind": "stream",
        "count": len(bodies),
        "target_of": sorted(pointers),
        "source": source,
    }


def view(labels, addr, count, stride=1):
    """Another labelled base into a table's bytes, with its own extent."""
    return {"labels": [labels], "addr": addr, "size": count * stride, "count": count}


def halves(r):
    """``[(start, end)]`` of a region's bytes: both halves of an ``addr_table``."""
    out = [(r["addr"], r["addr"] + r["size"])]
    if r["kind"] == "addr_table":
        out.append((r["hi"], r["hi"] + r["count"]))
    return out


def finish(source, psid, regions, mem, bad=()):
    """The truth record: ``regions`` in address order and their ``parallel`` groups, with
    ``mismatches``: ``bad`` and each byte of a non-state region where the library's memory
    ``mem`` differs from the PSID image."""
    base, _, body = sid_body(psid)
    regions = sorted(regions, key=lambda r: r["addr"])
    miss = set(bad)
    for r in regions:
        if r.get("role") == "state":
            continue
        for s, e in halves(r):
            miss.update(
                a
                for a in range(s, e)
                if not 0 <= a - base < len(body) or body[a - base] != mem[a]
            )
    return {
        "source": source,
        "load": base,
        "size": len(body),
        "regions": regions + parallel(regions),
        "mismatches": sorted(miss),
    }


def grouped(rec, groups):
    """``rec`` with ``groups`` (lists of region labels) as its ``parallel`` groups."""
    regs = [r for r in rec["regions"] if r["kind"] != "parallel"]
    by = {r["labels"][0]: r for r in regs}
    for group in groups:
        rs = [by[g] for g in group if g in by]
        if len(rs) == len(group):
            regs.append(
                {"kind": "parallel", "labels": [r["labels"] for r in rs]}
                | {"addrs": [r["addr"] for r in rs], "addr": rs[0]["addr"]}
                | {"size": sum(r["size"] for r in rs), "count": rs[0]["count"]}
            )
    return rec | {"regions": regs}


def _steps(total, desc):
    return tqdm(total=total, desc=desc, file=sys.stderr, leave=False)


#: defMON's per-voice variables, ``VOICE_STRIDE`` apart (``pydefmon.spec`` binding names).
DEFMON_VOICE = (
    "slide_lo",
    "slide_hi",
    "mode",
    "depth",
    "detune",
    "vbit",
    "vmask",
    "pw_lo",
    "pw_hi",
    "freq_lo",
    "freq_hi",
    "sr",
    "ad",
    "wgh",
    "wgl",
)


def rising(lo, hi):
    """The length of the strictly rising run of the words ``hi << 8 | lo`` from entry 0."""
    n = 1
    while n < len(lo) and (hi[n] << 8 | lo[n]) > (hi[n - 1] << 8 | lo[n - 1]):
        n += 1
    return n


def _defmon_player(mem, facts):
    """defMON's per-voice variables and frequency tables, and the pitch entries that differ
    from ``NOTE_PITCH_LO/HI``."""
    from pydefmon import NOTE_PITCH_HI, NOTE_PITCH_LO, spec

    src, b = "pydefmon spec.build_facts", facts.binding
    voice = {n: b[n] for n in DEFMON_VOICE}
    regs = [
        records("voice", voice, spec.VOICE_STRIDE, 3, role="state", source=src),
        records("note_base", {"note_base": b["note_base"]}, spec.VOICE_STRIDE, 3)
        | {"role": "state", "source": src},
        records("note", {"note": b["note"]}, spec.VOICE_STRIDE, 3)
        | {"role": "state", "source": src},
    ]
    notes, bad = rising(NOTE_PITCH_LO, NOTE_PITCH_HI), []
    for half, ref in (("lo", NOTE_PITCH_LO), ("hi", NOTE_PITCH_HI)):
        rate, pitch = facts.tables[f"rate_{half}"], facts.tables[f"pitch_{half}"]
        bad += [pitch + i for i in range(notes) if mem[pitch + i] != ref[i]]
        regs.append(
            region(
                [f"rate_{half}", f"pitch_{half}"],
                rate,
                pitch + notes - rate,
                views=[view(f"pitch_{half}", pitch, notes)],
                source=f"{src} tables rate_{half}, pitch_{half}",
                size_from=f"pitch_{half} + the rising run of NOTE_PITCH_LO/HI words",
            )
        )
    return regs, bad


def _defmon_song(img, facts, tune):
    """defMON's song tables, sized by the packed song pydefmon's ``Tune`` reads."""
    from pydefmon._layout import STREAMS
    from pydefmon.tune import Jump

    src, t = "pydefmon spec.build_facts", facts.tables
    rows = max(tune.rows) + 1
    if any(y not in tune.rows and img.byte(t["rows_hi"] + y) for y in range(rows)):
        raise ValueError("defMON sidTAB rows are not dense")
    regs = [
        region(n, t[n], rows, source=src, size_from="Tune.rows: the packed rows")
        for n in ("rows_lo", "rows_hi", "dl")
    ]
    npat = max(tune.patterns) + 1
    if len(tune.patterns) != npat:
        raise ValueError("defMON patterns are not dense")
    ptrs = [img.ptr(t["pat_lo"], t["pat_hi"], p) for p in range(npat)]
    regs.append(
        addr_table("pat", t["pat_lo"], t["pat_hi"], ptrs, source=src)
        | {"size_from": "Tune.patterns: the packed patterns"}
    )
    skip = Jump if facts.flags["uncounted"] else ()
    for n in ("v1", "v2", "v3"):
        read = [
            y for y, s in tune.chips[0].items() if n != "v3" or not isinstance(s, skip)
        ]
        regs.append(
            region(n, t[n], max(read) + 1, source=src)
            | {"size_from": "Tune.chips: the rows the walk from the init cursor reads"}
        )
    rule = "fixed" if facts.flags["fixed"] else "stream"
    bodies = [(a, a + STREAMS.read(img, a, rule, f"p{a}").size) for a in ptrs]
    regs.append(stream("pattern bodies", bodies, [t["pat_lo"]], f"STREAMS {rule}"))
    bodies = [
        (a, a + STREAMS.read(img, a, "row", f"r{a}").size)
        for a in (img.ptr(t["rows_lo"], t["rows_hi"], y) for y in range(rows))
        if a >> 8
    ]
    regs.append(stream("sidTAB row bodies", bodies, [t["rows_lo"]], "STREAMS row"))
    return regs


@functools.lru_cache(maxsize=1)
def defmon_facts(psid):
    """``(replay image, memory, play's entry, build facts)`` of a defMON replay."""
    from pydefmon import DefmonPlayer, spec
    from pydefmon.defmon_player import replay_image

    img = replay_image(psid)
    player = DefmonPlayer(img)
    mem = bytes(player.memory)
    base = spec.entry_base(mem, player.entry)
    return img, mem, player.entry, spec.build_facts(mem, base, player.entry)


def defmon(psid):
    """automatas: the tables ``pydefmon`` places for a defMON replay."""
    from pydefmon import Tune

    steps = _steps(3, "pydefmon")
    img, mem, entry, facts = defmon_facts(psid)
    tune = Tune.from_replay(mem, facts.base, entry)
    steps.update()
    regs, bad = _defmon_player(mem, facts)
    steps.update()
    regs += _defmon_song(img, facts, tune)
    steps.update()
    steps.close()
    return finish("pydefmon", psid, regs, mem, bad)


#: GoatTracker 2's per-channel variable groups (player.s): seven variables per channel.
GT2_GROUPS = ("mt_chnsongptr", "mt_chnfx", "mt_chnsongnum", "mt_chnvibtime", "mt_chnad")
GT2_GROUP = 7
#: The player.s handler of each jump-table entry: ``mt_tick0_12`` serves commands 1 and 2.
GT2_JUMPS = {
    "mt_tick0jumptbl": ("mt_tick0_", "0 12 12 34 34 5 6 7 8 9 a b c d e f"),
    "mt_effectjumptbl": ("mt_effect_", "0 12 12 3 4"),
}
#: The player.s label of each instrument column of ``PackedLayout.cols``.
GT2_INS = {
    "ad": "mt_insad",
    "sr": "mt_inssr",
    "wave": "mt_inswaveptr",
    "pulse": "mt_inspulseptr",
    "filt": "mt_insfiltptr",
    "vib": "mt_insvibparam",
    "vibdelay": "mt_insvibdelay",
    "gate": "mt_insgatetimer",
    "first": "mt_insfirstwave",
}
GT2_TABLES = (
    ("wlen", "mt_wavetbl", "mt_notetbl"),
    ("plen", "mt_pulsetimetbl", "mt_pulsespdtbl"),
    ("flen", "mt_filttimetbl", "mt_filtspdtbl"),
)
GT2_SPEED = ("mt_speedlefttbl", "mt_speedrighttbl")


def gt2_ends(sym, code):
    """``{label: end}`` of player.s' labels ``sym`` in ``code``, each up to the next."""
    at = sorted(
        (v, k)
        for k, v in sym.items()
        if k.startswith("mt_") and isinstance(v, int) and code[0] <= v < code[1]
    )
    return {k: n for (_, k), (n, _) in zip(at, at[1:] + [(code[1], "")])}


def _gt2_player(sym, code, mem, channels):
    """GoatTracker 2's jump tables, funktempo table and channel variables, and the jump
    entries that are not their handlers' low bytes."""
    after = gt2_ends(sym, code)
    regs, bad = [], []
    for name, (prefix, cmds) in GT2_JUMPS.items():
        targets = [sym[prefix + c] for c in cmds.split()]
        if after[name] - sym[name] != len(targets):
            raise ValueError(f"{name} is not {len(targets)} entries")
        at = sym[name]
        bad += [at + i for i, t in enumerate(targets) if mem[at + i] != t & 0xFF]
        regs.append(
            region(name, at, len(targets), "addr_lo", targets=targets)
            | {"source": "gt2spec label; player.s handler labels"}
        )
    name = "mt_funktempotbl"
    regs.append(
        region(name, sym[name], after[name] - sym[name], source="gt2spec labels")
    )
    for name in GT2_GROUPS:
        fields = {
            k: v
            for k, v in sym.items()
            if k.startswith("mt_chn") and sym[name] <= v < sym[name] + GT2_GROUP
        }
        regs.append(
            records(name, fields, GT2_GROUP, channels, role="state")
            | {"source": "gt2spec labels; seven variables per channel"}
        )
    return regs, bad


def gt2_song(lay, mem):
    """GoatTracker 2's song tables of a ``PackedLayout``."""
    from pygoattracker.packed import packed_orderlist, pattern_rows

    src = "pygoattracker PackedLayout"
    regs = [
        region("mt_freqtbllo", lay.freq_addr, lay.notes, source=src),
        region("mt_freqtblhi", lay.freq_addr + lay.notes, lay.notes, source=src),
    ]
    songs = [
        mem[lay.songtbl + i] | mem[lay.songtbl_hi + i] << 8
        for i in range(lay.songs * lay.channels)
    ]
    regs.append(
        addr_table("mt_songtbl", lay.songtbl, lay.songtbl_hi, songs, source=src)
    )
    regs.append(
        addr_table("mt_patttbl", lay.patt_lo, lay.patt_hi, lay.patt_addrs, source=src)
    )
    for k, col in enumerate(lay.cols):
        at = lay.ins_start + k * lay.num_instr
        regs.append(region(GT2_INS[col], at, lay.num_instr, source=src))
    pos = lay.tstart
    for length, left, right in GT2_TABLES + (("slen", *GT2_SPEED),):
        n = getattr(lay, length) + (lay.zeros if length == "slen" else 0)
        regs.append(region(left, pos, n, source=f"{src} tstart, {length}"))
        regs.append(region(right, pos + n, n, source=f"{src} tstart, {length}"))
        pos += 2 * n
    order = [(a, packed_orderlist(mem, a)[1]) for a in lay.order_addrs]
    regs.append(stream("orderlists", order, [lay.songtbl], "packed_orderlist"))
    patts = [(a, pattern_rows(mem, a)[1]) for a in lay.patt_addrs]
    regs.append(stream("patterns", patts, [lay.patt_lo], "pattern_rows"))
    return regs


@functools.lru_cache(maxsize=1)
def gt2_found(psid):
    """``(model, binding)``: ``decompile_sid``'s model of a packed GoatTracker 2 tune and
    ``gt2spec``'s match of its player."""
    os.environ.setdefault("PYSID_TUNECACHE", str(ROOT / "fixtures" / "tunecache"))
    from pygoattracker import decompile_sid, gt2spec

    model = decompile_sid(psid)
    return model, gt2spec.binder(model).match(model.image.mem)


def goattracker(psid):
    """incoherent: the tables ``pygoattracker`` places for a packed GoatTracker 2 tune:
    ``decompile_sid``'s layout for the song data, ``gt2spec`` labels for the player's.
    """
    from pygoattracker import gt2spec

    steps = _steps(3, "pygoattracker")
    model, found = gt2_found(psid)
    lay, mem = model.info.layout, bytes(model.image.mem)
    steps.update()
    regs, bad = _gt2_player(found.symbols, model.info.code, mem, lay.channels)
    steps.update()
    rec = finish("pygoattracker", psid, regs + gt2_song(lay, mem), mem, bad)
    steps.update()
    steps.close()
    clear = {
        "labels": ["mt_chnsongptr"],
        "addr": found.symbols["mt_chnsongptr"],
        "size": gt2spec.layout(found)["resetlen"] + 1,
        "source": "gt2spec layout resetlen: play's clear of the channel variables",
    }
    return rec | {"blocks": [clear]}


#: SID-Wizard player tables by access idiom: pattern, operand offset, entries, entry size.
SW_IDIOMS = {
    "SMALLFXTBL": ("48 4A 4A 4A 4A A8 B9 {t:w} 8D", 2, 14, 1),
    "BIGFXTABLE": ("0A A8 B9 {t:w} 8D ?? ?? B9", 2, 31, 2),
    "NOTEFXTBL": ("A8 B9 {t:w} 8D ?? ?? BD", 0x78, 8, 1),
    "slDither": ("4E ?? ?? D0 ?? AC ?? ?? B9 {t:w} 8D", 0, 25, 1),
    "ADSR_OFFS": ("4A 4A 4A 4A A8 B9 {t:w} 18 69", 0, 16, 1),
    "ADSR_EXPTB": ("A8 68 79 {t:w}", 0, 14, 1),
    "LOGTBL": ("AA 98 7D {t:w}", 0, 16, 1),
}
SW_NOTES = 96
SW_EXPTABH_ZEROS = 11
SW_CHORD_ENDS = (0x7E, 0x7F)


@functools.lru_cache(maxsize=1)
def sw_found(data):
    """``(names, mem)``: pysidwizard's playspec binding of the player, else the names each
    binder stage matches, and the memory init leaves."""
    from pysidtracker import SidImage
    from pysidtracker.disasm import image_after_init

    import pysidwizard.playspec_effects as pe
    from pysidwizard import parse_sid_song
    from pysidwizard import playspec as ps

    mem = bytes(image_after_init(SidImage.from_sid(data)).window(0, 0x10000))
    player = parse_sid_song(data, 1).player
    variant = (player.features, player.quirks)
    try:
        return dict(ps._found(mem, None, variant)), mem
    except ValueError:
        pass
    scan = ps._Scan(mem, ps._flags(*variant))
    _, play, common, _ = ps._entries(mem)[0]
    scan.put("PLAYER", "player", play)
    scan.at("PLAYER", play, ps._PLAYER)
    stages = (
        lambda: ps._commonregs(scan, common),
        lambda: ps._dotrack(scan),
        lambda: ps._cntplay(scan),
        lambda: ps._subroutines(scan),
        lambda: pe._effects(scan),
    )
    for stage in stages:
        try:
            stage()
        except (ValueError, KeyError):
            pass
    return dict(scan.found), mem


@functools.lru_cache(maxsize=1)
def _sw_located(data):
    """pysidwizard's accepted ``(Layout, tables)`` for ``data``."""
    import pysidwizard.sidreader as sr

    cap = {}
    locate, assemble = sr._locate_swm, sr._assemble

    def locating(image, strategies):
        cap["loc"] = locate(image, strategies)
        return cap["loc"]

    def assembling(lay, tables, rd):
        cap.setdefault("asm", []).append((lay, tables))
        return assemble(lay, tables, rd)

    sr._locate_swm, sr._assemble = locating, assembling
    try:
        sr.parse_sid(data)
    finally:
        sr._locate_swm, sr._assemble = locate, assemble
    lay = cap["loc"].candidate
    return lay, next(t for c, t in cap["asm"] if c is lay)


def _sw_idioms(mem):
    """``(regions, {name: address})`` of the player tables found by their access idiom."""
    from pysidtracker import CodePattern, find_code_all

    from pysidwizard import playspec as ps

    image, out, at = ps.image(mem), [], {}
    for name, (text, minus, count, stride) in SW_IDIOMS.items():
        hits = {m.captures["t"] for m in find_code_all(image, CodePattern(text))}
        if len(hits) == 1:
            at[name] = hits.pop() + minus
            if name != "ADSR_EXPTB":
                out.append(
                    region(name, at[name], count, stride=stride)
                    | {"source": "player.asm access idiom and size"}
                    | ({"kind": "words"} if stride == 2 else {})
                )
    return out, at


def sw_player(found, mem):
    """The SID-Wizard player's own tables and per-voice variables, and the ADSR_EXPTB found
    elsewhere than right before EXPTABH."""
    from pysidwizard import playspec as ps

    out = []
    bunches = [names for gate, names in ps._BUNCHES if gate != "sidg"]
    for names in bunches + [ps._CONST_BUNCH]:
        known = [(k, n) for k, n in enumerate(names) if n in found]
        if known:
            k, n = known[0]
            fields = {f.upper(): found[n] - k + j for j, f in enumerate(names)}
            label = f"{names[0].upper()}..{names[-1].upper()}"
            out.append(
                records(label, fields, ps.VOICE_STRIDE, ps.CHANNELS, role="state")
                | {"source": f"pysidwizard playspec {n}; player.asm bunch"}
            )
    idioms, at = _sw_idioms(mem)
    fh, fl = found["freqtbh"], found["freqtbl"]
    exptabh = fh - SW_EXPTABH_ZEROS
    head = at.get("ADSR_EXPTB", exptabh)
    bad = [head] if head not in (exptabh, exptabh - SW_IDIOMS["ADSR_EXPTB"][2]) else []
    out.append(
        region(
            ["ADSR_EXPTB", "EXPTABH"] if head < exptabh else ["EXPTABH"],
            head,
            fl - head,
            views=[
                view("EXPTABH", exptabh, fl - exptabh),
                view("FREQTBH", fh, SW_NOTES),
            ],
            source="pysidwizard playspec freqtbh; player.asm ADSR_EXPTB..ENDEXPTABH",
            size_from="ENDEXPTABH is FREQTBL (pysidwizard playspec freqtbl)",
        )
    )
    out.append(region("FREQTBL", fl, SW_NOTES, source="pysidwizard playspec freqtbl"))
    return out + idioms, bad


def sw_tempo_chords(data, mem):
    """The chord and tempo tables of a SWP layout, and the chord pointers that are not the
    chords' starts."""
    import pysidwizard.sidreader as sr

    lay, _ = _sw_located(data)
    swp = {
        n: lay.ptr_base + (mem[lay.ptr_base + p] | mem[lay.ptr_base + p + 1] << 8)
        for n, p in sr._SWP_TABLE_OFFSETS.items()
    }
    src = "pysidwizard swp layout"
    chords = bytes(mem[lay.chord_base : lay.chord_base + lay.chord_len])
    starts = [0] + [i + 1 for i, b in enumerate(chords) if b in SW_CHORD_ENDS]
    at = swp["chord_ptr"] + 1
    bad = [at + k for k, s in enumerate(starts) if mem[at + k] != s]
    return [
        region("CHORDS", lay.chord_base, lay.chord_len, source=src),
        region("TEMPOTBL", lay.tempo_base, lay.fmt.restemp_shift + lay.tempo_len)
        | {"source": src}
        | {"size_from": "RESTEMP main/track tempos and the tempo programs"},
        region("TEMPOPTR", swp["tempo_ptr"], swp["chord_ptr"] - swp["tempo_ptr"])
        | {"source": f"{src}: SWP1 offsets"},
        region(
            "CHDPTRLO",
            swp["chord_ptr"],
            len(starts),
            source=f"{src}: SWP1 offsets; SETCHDP lda CHDPTRLO,y",
            size_from="chords 0..N, N the $7E/$7F ends in CHORDS; entry N+1 is its end",
        ),
    ], bad


def sw_song(data):
    """The song data of the layout pysidwizard's reader accepts."""
    import pysidwizard.sidreader as sr

    lay, tables = _sw_located(data)
    byte, _ = sr._memory_accessors(data, lay.load, sr._sid_header(data).data_start)

    def ptr(lo, hi, k):
        raw = byte(lo + k) | byte(hi + k) << 8
        return sr._resolve_ptr(raw, lay.ptr_base, lay.load, lay.end, lay.reloc)

    src = "pysidwizard swp layout"
    insts = [ptr(lay.inst_lo, lay.inst_hi, k) for k in range(lay.inst_hi - lay.inst_lo)]
    pats = [ptr(lay.ptn_lo, lay.ptn_hi, k) for k in range(1, lay.pat_amount + 1)]
    out = [
        addr_table("INSPTR", lay.inst_lo, lay.inst_hi, insts, source=src),
        addr_table("PPTR", lay.ptn_lo + 1, lay.ptn_hi + 1, pats, source=src)
        | {"size_from": "patterns 1..pat_amount; entry 0 is reserved"},
    ]
    sub = tables.subtune_base
    out.append(
        region("SUBTUNES", sub, tables.subtunes, "records", lay.fmt.subtune_block)
        | {"source": src}
    )
    for k in range(tables.subtunes * lay.fmt.channels):
        blk = sr._subtune_block_addr(sub, k, lay.fmt)
        start = ptr(blk, blk + 1, 0)
        end = sr._stream_end(byte, start, "sequence")
        out.append(region(f"SEQUENCE{k}", start, end - start, source=src))
    ends = [(a, sr._stream_end(byte, a, "pattern")) for a in pats]
    out.append(stream("patterns", ends, [lay.ptn_lo + 1], f"{src}: pattern grammar"))
    bodies = sorted(set(insts)) + [lay.chord_base or lay.end]
    out.append(stream("instruments", list(zip(bodies, bodies[1:])), [lay.inst_lo], src))
    return out


def sidwizard(psid):
    """emomyst: the tables ``pysidwizard`` places for a SID-Wizard export: its .sid reader's
    layout for the song data, its playspec binder and player.asm idioms for the player's.
    """
    steps = _steps(2, "pysidwizard")
    found, mem = sw_found(psid)
    player, bad = sw_player(found, mem)
    steps.update()
    song = sw_song(psid)
    chords, bad2 = sw_tempo_chords(psid, mem)
    steps.update()
    steps.close()
    regs = player + song + chords
    return grouped(finish("pysidwizard", psid, regs, mem, bad + bad2), [])


V6 = "FXDRIVER version 6 (08/07/1988)"
#: The command jump tables of the shipped driver: voice, low half, high half.
FOLLIN_JUMPS = (("A", 0x6CB7, 0x6CF6), ("B", 0x6CCC, 0x6D0B), ("C", 0x6CE1, 0x6D20))
#: Commands $80-$94: v6's twenty, $87 GOTO in place of FREQS, and $94 SETPWM.
FOLLIN_COMMANDS = 21
FOLLIN_GOSUB, FOLLIN_RETURN = 10, 11
FOLLIN_NOTES = (0x6D35, 0x6D96, 97)
FOLLIN_FX = (0x6DF7, 0x6E0D, 22)
FOLLIN_FX_PATCH = (0x622E, 0x6231, 3)
FOLLIN_VOICES = (0, 2, 4)
STOPS = ("JMP", "RTS", "RTI")
LDA_IMM, LDA_ABSX = OPCODE["LDA", "imm"], OPCODE["LDA", "absx"]
STA_ABSX = OPCODE["STA", "absx"]
STORES = ((OPCODE["STA", "zp"], 5), (OPCODE["STA", "abs"], 6))


def _decodes(mem, start, limit=64):
    """The ``[(address, mnemonic, operand)]`` of the code at ``start`` up to its first jump
    or return, or None where it meets an illegal opcode or ``BRK`` first."""
    from deity_informant_6502.isa import ILLEGAL_OPCODES, MODE_LEN, OPCODES

    out, a = [], start
    for _ in range(limit):
        op = mem[a]
        if op in ILLEGAL_OPCODES or op == 0:
            return None
        mn, mode = OPCODES[op]
        n = MODE_LEN[mode]
        out.append((a, op, mem[a + 1] | mem[a + 2] << 8 if n == 3 else mem[a + 1]))
        if mn in STOPS:
            return out
        a += n
    return None


def _operands(code, opcode):
    """The absolute operands of ``code``'s instructions of ``opcode``."""
    return [arg for _, op, arg in code or () if op == opcode]


def _idiom(mem, lo, hi):
    """Whether ``mem`` holds ``LDA lo,X``, a store of it (``STA zp`` or ``STA abs``) and
    ``LDA hi,X``: a pointer or jump operand loaded from a split table."""
    a = bytes([LDA_ABSX, lo & 0xFF, lo >> 8])
    b = bytes([LDA_ABSX, hi & 0xFF, hi >> 8])
    at = mem.find(a)
    while at >= 0:
        if any(mem[at + 3] == op and mem[at + k : at + k + 3] == b for op, k in STORES):
            return True
        at = mem.find(a, at + 1)
    return False


def equal_tempered(n):
    """The SID frequency word of note ``n`` from C0: A4 = 440 Hz on the NTSC clock."""
    return min(0xFFFF, int(440 * 2 ** ((n - 57) / 12) * (1 << 24) / c64.NTSC.clock_hz))


def _follin_jumps(mem, bad):
    """The command jump tables and the gosub return stacks their GOSUB handlers push to."""
    regs, stacks = [], []
    for voice, lo, hi in FOLLIN_JUMPS:
        targets = [mem[lo + i] | mem[hi + i] << 8 for i in range(FOLLIN_COMMANDS)]
        bad += [lo + i for i, t in enumerate(targets) if _decodes(mem, t) is None]
        if not _idiom(mem, lo - 0x80, hi - 0x80):
            bad.append(lo)
        regs.append(
            addr_table(
                f"{voice}_JUMP",
                lo,
                hi,
                targets,
                source=f"{V6} {voice}_JUMP_LO/HI, LDA {voice}_JUMP_LO-128,X",
                size_from="commands $80-$94 of the shipped driver",
            )
        )
        push = _operands(_decodes(mem, targets[FOLLIN_GOSUB]), STA_ABSX)
        pull = _operands(_decodes(mem, targets[FOLLIN_RETURN]), LDA_ABSX)
        if len(push) != 2 or push != pull:
            bad.append(lo + FOLLIN_GOSUB)
            continue
        stacks.append((voice, *push))
    halves_at = sorted(a for _, lo, hi in FOLLIN_JUMPS for a in (lo, hi))
    tiles = halves_at + [FOLLIN_NOTES[0]]
    if any(b - a != FOLLIN_COMMANDS for a, b in zip(tiles, tiles[1:])):
        bad.append(halves_at[0])
    depth = {h - s for _, s, h in stacks}
    if len(depth) != 1:
        bad += [s for _, s, _ in stacks]
    for voice, s, h in stacks:
        src = "shipped GOSUB (STA ,X) and RETURN (LDA ,X); depth: low to high half"
        for half, at in (("LO", s), ("HI", h)):
            regs.append(
                region(f"{voice}_STACK_{half}", at, h - s, role="state", source=src)
            )
    return regs


def _follin_fx(mem, bad):
    """The effect pointer tables, the effect lists they point at and init's patch table."""
    lo, hi, n = FOLLIN_FX
    ptrs = [mem[lo + i] | mem[hi + i] << 8 for i in range(n)]
    if not _idiom(mem, lo, hi):
        bad.append(lo)
    bodies = []
    for p in ptrs:
        a = p
        while mem[a] < 0x80:
            if mem[a] not in FOLLIN_VOICES:
                bad.append(a)
            a += 3
        bodies.append((p, a + 1))
    lo2, hi2, n2 = FOLLIN_FX_PATCH
    patch = [mem[lo2 + i] | mem[hi2 + i] << 8 for i in range(n2)]
    bad += [lo2 + i for i, t in enumerate(patch) if mem[t - 1] != LDA_IMM]
    if not _idiom(mem, lo2, hi2):
        bad.append(lo2)
    return [
        addr_table(
            "FX_TAB",
            lo,
            hi,
            ptrs,
            source=f"{V6} FX_TAB1/FX_TAB2, LDA FX_TAB1,X; init only",
        ),
        stream("effect lists", bodies, [lo], f"{V6} FX: voice, DW pattern, ..., $FF"),
        addr_table(
            "FX_PATCH",
            lo2,
            hi2,
            patch,
            source="shipped init: the LDA #imm operand of each voice; init only",
        ),
    ]


def follin(psid):
    """ghouls: Stephen Ruddy's FXDRIVER as shipped in Ghouls'n'Ghosts, declared from its
    version 6 source and the shipped differences, each declaration checked against the
    image (``mismatches``: the addresses where a check fails)."""
    load, _, body = sid_body(psid)
    mem = bytes(load) + body + bytes(0x10000 - load - len(body))
    bad = []
    regs = _follin_jumps(mem, bad) + _follin_fx(mem, bad)
    lo, hi, n = FOLLIN_NOTES
    words = [mem[lo + i] | mem[hi + i] << 8 for i in range(n)]
    bad += [lo + i for i, w in enumerate(words) if abs(w - equal_tempered(i)) > 1]
    src = f"{V6} NOTES_LO/NOTES_HI, C0..C8 equal-tempered (NTSC), C8 clamped to $FFFF"
    regs += [
        region("NOTES_LO", lo, n, source=src),
        region("NOTES_HI", hi, n, source=src),
    ]
    rec = finish(f"follin: {V6} and the shipped driver", psid, regs, mem, bad)
    pairs = [[f"{v}_STACK_LO", f"{v}_STACK_HI"] for v, _, _ in FOLLIN_JUMPS]
    return grouped(rec, pairs + [["NOTES_LO", "NOTES_HI"]])


SOURCES = {
    "pydefmon": defmon,
    "pygoattracker": goattracker,
    "pysidwizard": sidwizard,
    "follin": follin,
}


def build(reader, psid_path):
    """The truth record ``reader`` gives for the PSID at ``psid_path``."""
    return SOURCES[reader](pathlib.Path(psid_path).read_bytes())
