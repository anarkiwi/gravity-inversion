"""sidlifter/eventlog.py and sidlifter/irmodule.py: read sites of synthetic C, fuzz players
against their originals, and the five tunes against their hand C's reads of the same data.
"""

import json
import pathlib

import numpy as np
import pytest
from jennings.acme import assemble

from _lifts import TUNES
from sidlifter import (
    fuzzplayer,
    irflow,
    irmodule,
    sidtrace,
)

from sidlifter import (
    eventlog,
    footprint,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIX = ROOT / "fixtures"
COMMANDO = ROOT / "tunes" / "commando" / "build"
PSIDS = {
    "commando": COMMANDO / "ref.sid",
    "emomyst": FIX / "Emomyst.sid",
    "ghouls": FIX / "Ghouls_n_Ghosts.sid",
    "incoherent": FIX / "Incoherent_Nightmare_tune_2.sid",
    "automatas": FIX / "Automatas.sid",
}
#: The original's dispatch tables ``[lo, hi)``, branch offsets and jump vectors it stores
#: into its own code: the hand C dispatches with a switch instead and reads none of them.
DISPATCH = {
    "emomyst": [(0x19F1, 0x1A00), (0x1A6E, 0x1AAE)],
    "ghouls": [(0x6CB7, 0x6D35)],
    "incoherent": [(0x0C4F, 0x0C64)],
}
#: Song bytes the original reads into a cell its build never reads ``[lo, hi)``: Emomyst's
#: chord rows' detune column, which the hand C skips.
UNUSED = {"emomyst": [(0x21CC, 0x21CD), (0x223B, 0x223C)]}
#: Dispatch tables ``[lo, hi)`` the hand C reads but the generated C does not: the branch
#: offsets the original stores into its own code, which the lift's switch takes in their place.
SWITCHED = {"emomyst": [(0x1931, 0x1939)]}
HAND_CYCLES = 20_000_000


def test_same_values():
    """A write is a refresh when its register already holds the value."""
    got = eventlog.same_values([0, 1, 0, 1, 0], [1, 2, 1, 3, 1])
    assert got.tolist() == [False, False, True, False, True]


def test_reference_song_data():
    """Song data: the loaded bytes of no instruction the original never writes (not the
    operands play patches); its reads are the play calls'."""
    psid, labels = _fuzz("smc", 4, "direct")
    at = {k: a for a, k in reversed(labels)}
    load, _, _, image = sidtrace.psid_parts(psid)
    assert np.flatnonzero(eventlog.song_mask(psid)).tolist() == list(
        range(load, load + len(image))
    )
    loaded = eventlog.song_mask(psid, [at["init"], at["sf"]])
    assert not loaded[at["sf"] + 1] and loaded[at["sf"] + 2]
    _, _, reads, mask = eventlog.reference(psid, 20, 0, eventlog.song_mask(psid))
    assert mask[at["song"]] and mask[at["freqlo"]] and not mask[at["sf"] + 1]
    assert len(reads) and (reads["frame"] > 0).all() and mask[reads["addr"]].all()


def test_origins():
    """Region, held span and code span origins of a cgen header."""
    h = "#define R0_ORG 0x00F0\n#define C0_ORG 0x139E\n#define CODE_ORG 0x1000\n"
    h += "#define IMG_ORG 0x0800\n"
    assert eventlog.origins(h) == {"R0": 0xF0, "C0": 0x139E, "CODE": 0x1000}


def test_block_views():
    """A packed block's positions map to their addresses at each array it holds and each run
    it lists; an array with no origin or at an address expression maps nothing."""
    h = "#define B0_ORG 0x1368\n#define table0_ORG 0x13A2\n#define O0_0_ORG 0x14E6\n"
    h += "#define table0 ((const uint8_t *)(B0 + 58))\n#define O0_0 ((const uint8_t *)(B0 + 321))\n"
    h += "#define C0 (B0 + 0)\n#define R0 (B0 + (R0_ORG - B0_ORG))\n"
    h += "#define CGEN_B1_LO                                                    \\\n"
    h += "  0x0FE4, 0x1019\n#define CGEN_B1_POS 0, 1\n"
    assert eventlog.block_views(h) == {
        "B0": {58: 0x13A2, 321: 0x14E6},
        "B1": {0: 0x0FE4, 1: 0x1019},
    }
    regions = eventlog.regions_of({"B0": 0x1368}, h)
    assert regions["B0"] == {0: 0x1368, 58: 0x13A2, 321: 0x14E6}


def test_block_views_empty_object():
    """An object of no bytes at an array's position leaves the array's origin there."""
    h = "#define B0_ORG 0x1000\n#define array8_ORG 0x1024\n#define array8_LEN 15\n"
    h += "#define array8 ((uint8_t *)(B0 + 0))\n"
    h += "#define O0_10_ORG 0x1000\n#define O0_10_LEN 0\n"
    h += "#define O0_10 ((const uint8_t *)(B0 + 0))\n"
    assert eventlog.block_views(h) == {"B0": {0: 0x1024}}


def test_unfold():
    """Constant bytes the .c reads by name become loads of their original addresses; a
    header without them is unchanged."""
    h = "#ifndef H\n#define CODE_ORG 0x1000\n#define R0_ORG 0x00F0\n"
    h += "#define CODE_KB30 0x06\n#define R0_K1 0x7F\n#define Q_K2 0x01\n#endif\n"
    assert eventlog.unfold(h) == (
        "#ifndef H\n#define CODE_ORG 0x1000\n#define R0_ORG 0x00F0\n"
        "#define CODE_KB30 (cgen_k[0x1B30])\n#define R0_K1 (cgen_k[0x00F1])\n"
        "#define Q_K2 0x01\n"
        "static unsigned char cgen_k[0x10000] = {[0x1B30] = 0x06, [0x00F1] = 0x7F};\n"
        "#endif\n"
    )
    assert eventlog.unfold(
        HEADER.replace("#define CODE_K6 0x02\n", "")
    ) == HEADER.replace("#define CODE_K6 0x02\n", "")


def test_pointer():
    """Constant pointers of IR operands, nested and through struct fields; a value has
    none."""
    gep = "getelementptr inbounds ([4 x i8], ptr @C0, i64 0, i64 3)"
    assert irmodule.pointer(gep) == ("C0", 3)
    nested = f"getelementptr inbounds (i8, ptr {gep}, i64 2)"
    assert irmodule.pointer(nested) == ("C0", 5)
    dynamic = "getelementptr (i8, ptr @C0, i64 %x)"
    assert irmodule.pointer(dynamic) == ("C0", None)
    assert irmodule.pointer(f"getelementptr (i8, ptr {dynamic}, i64 3)") == ("C0", None)
    s = "getelementptr inbounds ({ [2 x i8], i16 }, ptr @s, i64 0, i32 1)"
    assert irmodule.pointer(s) == ("s", 2) and irmodule.pointer("%5") is None
    assert irmodule.size("<{ i8, [3 x i16] }>") == 7


def test_local_aggregate_gep():
    """Inline aggregate types can contain commas before the base pointer."""
    ir = """define i8 @load() {
  %local = alloca { i8, i8 }
  %p = getelementptr { i8, i8 }, ptr %local, i32 0, i32 1
  %b = load i8, ptr %p, align 1
  ret i8 %b
}"""
    _, sites = irmodule.instrument(ir, {}, {})
    assert not sites


def test_pointer_named_types():
    """A named struct type is laid out by its body: a record array's field of a constant
    record is at the record's size times its index plus the field's offset."""
    text = (
        "%struct.voice = type { i8, i16, [2 x i8] }\n"
        "@voices = global [3 x %struct.voice] zeroinitializer, align 1\n"
        "  %p = getelementptr inbounds %struct.voice, ptr @voices, i64 %i, i32 2\n"
    )
    named = irmodule.types(text)
    assert named == {"%struct.voice": "{ i8, i16, [2 x i8] }"}
    assert irmodule.globals_of(text) == {"voices": 15}
    gep = "getelementptr inbounds (%struct.voice, ptr @voices, i64 2, i32 2, i64 1)"
    assert irmodule.pointer(gep, named) == ("voices", 2 * 5 + 3 + 1)
    assert irmodule.source_type(text.splitlines()[2]) == "%struct.voice"
    assert irmodule.source_type(gep) == "%struct.voice"


PLAYER = """#include <stdint.h>
#include "player.h"
void io_write(uint16_t a, uint8_t v);
uint8_t io_read(uint16_t a);
void trap(uint16_t k);
uint8_t C0[C0_LEN] = {C0_INIT};
uint8_t R0[2];
#define R1 (C0 + (R1_ORG - C0_ORG))
static const uint8_t K0[] = {0, 7};
static __attribute__((noinline)) uint8_t rdC0(uint16_t p, uint8_t y) {
  uint16_t o = p - C0_ORG + y;
  return o < C0_LEN ? C0[o] : 0;
}
static void f1(uint8_t v1) {
  uint8_t n = rdC0(C0_ORG + 4, R1[v1]);
  R1[v1] = (R1[v1] + 1) & 3;
  io_write(0xD400 + K0[v1], C0[n]);
  io_write(0xD404 + K0[v1], 0x41);
}
void cgen_init(uint8_t a) {
  R0[0] = io_read(0xD012);
  R1[0] = R1[1] = a;
}
void cgen_play(uint8_t a) {
  (void)a;
  f1(0);
  f1(1);
  io_write(0xD418, C0[2 + R0[0]]);
  io_write(0xD417, CODE_K6);
}
"""
HEADER = """#define C0_ORG 0x1000
#define C0_LEN 10
#define C0_INIT 0x11, 0x22, 0x33, 0x44, 1, 0, 2, 1, 0, 0
#define R0_ORG 0x0002
#define R1_ORG 0x1008
#define CODE_ORG 0x1000
#define CODE_K6 0x02
"""


def test_synthetic_player(tmp_path):
    """Sites (a byte read by name too, not K0) and kinds: event at the position play
    advances, lookup at its value, else table; each song byte read logged with its copy
    and site, then its stores and SID writes; I/O replayed; init's reads not logged."""
    path = tmp_path / "player.c"
    path.write_text(PLAYER, encoding="ascii")
    path.with_suffix(".h").write_text(HEADER, encoding="ascii")
    song = np.zeros(0x10000, bool)
    song[0x1000:0x1008] = True
    player = eventlog.Player(path, tmp_path, song, ["f1"])
    lines = PLAYER.split("\n")
    assert {(lines[l - 1].strip()[:20], fn, k) for fn, l, _, k in player.sites} == {
        ("uint8_t n = rdC0(C0_", "f1", "event"),
        ("uint8_t n = rdC0(C0_", "f1", "table"),
        ("R1[v1] = (R1[v1] + 1", "f1", "table"),
        ("io_write(0xD400 + K0", "f1", "lookup"),
        ("io_write(0xD418, C0[", "cgen_play", "table"),
        ("io_write(0xD417, COD", "cgen_play", "table"),
    }
    rec = player.run(0, 4, {0: [(0xD012, 1), (0xD012, 9)]})
    evs = list(eventlog.Log(rec, player.sites, player.origins))
    want = []
    for f in range(1, 5):
        n = [1, 0, 2, 1][(f - 1) % 4]
        for v in (0, 1):
            want += [
                (f, v, 0x1004 + (f - 1) % 4, n),
                (f, v, 0x1000 + n, 0x11 * (n + 1)),
            ]
        want += [(f, None, 0x1003, 0x44), (f, None, 0x1006, 2)]
    assert [(e["frame"], e["copy"], e["addr"], e["value"]) for e in evs[1:]] == want
    assert [e["kind"] for e in evs[1:7]] == ["event", "lookup"] * 2 + ["table"] * 2
    assert evs[0]["site"] is None and evs[0]["cells"][0] == [0, 2, 1, 0]
    assert evs[1]["region"] == "C0" and evs[1]["offset"] == 4
    assert evs[1]["cells"] == [[0, 0x1008, 1, 0]] and evs[1]["sid"] == []
    assert evs[2]["sid"] == [[0, 0, 0x22, 0], [0, 4, 0x41, 0]]
    assert evs[4]["sid"] == [[0, 7, 0x22, 0], [0, 11, 0x41, 0]]
    assert evs[8]["sid"][1] == [0, 4, 0x41, 1]
    assert (evs[6]["region"], evs[6]["offset"], evs[6]["sid"]) == (
        "C0",
        6,
        [[0, 23, 2, 0]],
    )


PROMOTED = """#include <stdint.h>
#include "promoted.h"
void io_write(uint16_t a, uint8_t v);
uint8_t C0[2] = {5, 6};
uint8_t S_3 = 1;
struct V0 {
  uint8_t f00;
  uint8_t f01;
};
struct V0 V0[2] = {{7, 2}, {8, 3}};
void cgen_init(uint8_t a) { (void)a; }
void cgen_play(uint8_t a) {
  (void)a;
  S_3 = C0[S_3 & 1];
  V0[S_3 & 1].f01 = S_3 + V0[1].f01;
  io_write(0xD400, S_3);
}
"""


def test_physical_fields():
    """Each original byte maps to one LLVM global even when C exposes field macros."""
    storage = {
        "group": {"kind": "fields", "backing": "group", "addresses": [7, 9, 11]},
        "phase": {"kind": "field", "backing": "group", "addresses": [9, 11]},
        "cursor": {"kind": "scalar", "backing": "cursor", "addresses": [20]},
        "table": {"kind": "field", "backing": "table", "addresses": [30, 32]},
    }
    cells = eventlog.promoted_cells({"inventory": {"layouts": [{"storage": storage}]}})
    assert eventlog.regions_of({}, "", cells) == {
        "cgen_k": {0: 0},
        "group": {0: 7, 1: 9, 2: 11},
        "cursor": {0: 20},
        "table": {0: 30, 1: 32},
    }


def test_promoted_cells(tmp_path):
    """Stores to a promoted scalar and to a field of a record array log the cells' original
    addresses; the bytes the original never writes read from them are reads."""
    path = tmp_path / "promoted.c"
    path.write_text(PROMOTED, encoding="ascii")
    path.with_suffix(".h").write_text("#define C0_ORG 0x2000\n", encoding="ascii")
    song = np.zeros(0x10000, bool)
    song[[0x2000, 0x2001, 0x1031]] = True
    cells = {"S_3": 0x1003, "V0[0].f01": 0x1011, "V0[1].f01": 0x1031}
    assert eventlog.cell_offset("V0[1].f01", eventlog.records(PROMOTED)) == ("V0", 3)
    player = eventlog.Player(path, tmp_path, song, (), cells)
    rec = player.run(0, 2)
    got = [(r["frame"], r["kind"], r["addr"], r["value"]) for r in rec]
    assert got == [
        (1, eventlog.READ, 0x2001, 6),
        (1, eventlog.CELL, 0x1003, 6),
        (1, eventlog.READ, 0x1031, 3),
        (1, eventlog.CELL, 0x1011, 9),
        (1, eventlog.SIDW, 0, 6),
        (2, eventlog.READ, 0x2000, 5),
        (2, eventlog.CELL, 0x1003, 5),
        (2, eventlog.READ, 0x1031, 3),
        (2, eventlog.CELL, 0x1031, 8),
        (2, eventlog.SIDW, 0, 5),
    ]


POINTERS = """#include <stdint.h>
#include "pointers.h"
void io_write(uint16_t a, uint8_t v);
static const uint8_t R0[] = {1, 2, 3, 4, 5, 6};
static const uint8_t *const ptrs_3010[] = {&R0[1], &R0[3]};
uint8_t S_0 = 0;
static __attribute__((noinline)) void out(const uint8_t *p, uint8_t y) {
  io_write(0xD400, p[y]);
}
void cgen_init(uint8_t a) { (void)a; }
void cgen_play(uint8_t a) {
  (void)a;
  out(ptrs_3010[S_0], 1);
  S_0 = (S_0 + 1) & 1;
}
"""


def test_pointer_table(tmp_path):
    """A read of a table of pointers reads its element's low and high bytes at their original
    addresses; a read through the pointer, passed to a function, reads the region it points
    into, its cell that region's."""
    path = tmp_path / "pointers.c"
    path.write_text(POINTERS, encoding="ascii")
    path.with_suffix(".h").write_text("#define R0_ORG 0x3000\n", encoding="ascii")
    song = np.zeros(0x10000, bool)
    song[0x3000:0x3014] = True
    tables = {
        "ptrs_3010": [([0x3010, 0x3011], [1, 3]), ([0x3012, 0x3013], [0x30, 0x30])]
    }
    rec = eventlog.Player(path, tmp_path, song, (), None, tables).run(0, 3)
    got = [
        (r["frame"], r["addr"], r["value"]) for r in rec if r["kind"] == eventlog.READ
    ]
    assert got == [
        (1, 0x3010, 1),
        (1, 0x3012, 0x30),
        (1, 0x3002, 3),
        (2, 0x3011, 3),
        (2, 0x3013, 0x30),
        (2, 0x3004, 5),
        (3, 0x3010, 1),
        (3, 0x3012, 0x30),
        (3, 0x3002, 3),
    ]
    text = irmodule.lower(path, [tmp_path, eventlog.DRIVER], ["CGEN_HOST"], passes=True)
    flow = irflow.Flow(irflow.sroa(text))
    assert {r[2] for r in flow.reads.values() if r[0] == "out"} == {("R0", 0)}
    assert irflow.merge_cells({("a", 1), ("a", 2)}) == (
        "a",
        0,
    )
    assert irflow.merge_cells({("a", 1), ("b", 1)}) == (
        None,
        0,
    )


def _fuzz(style, seed, seq=None):
    """``(psid, [(address, label)])`` of a fuzz player, labels sorted, their digits dropped."""
    psid, symbols = assemble(fuzzplayer.player(style, seed, seq=seq))
    digits = str.maketrans("", "", "0123456789")
    return psid, sorted((a, k.translate(digits)) for k, a in symbols.items())


FUZZ_FRAMES = 200


@pytest.mark.parametrize("seq", fuzzplayer.SEQ)
@pytest.mark.parametrize("style", ["loop", "jsr3", "fallthrough", "unrolled", "smc"])
@pytest.mark.parametrize("seed", [4, 13])
def test_fuzz(style, seed, seq):
    """Sequencer players (SID writes direct or shadowed): the generated C reads exactly the
    original's song bytes, call by call with values, score as events, frequency table as
    lookups, others (an unpatched operand) as tables; the log rebuilds the writes."""
    psid, labels = _fuzz(style, seed, seq)
    log, summary, orig, _ = eventlog.run_tune(psid, FUZZ_FRAMES)
    want = {"song": "event", "freqlo": "lookup", "freqhi": "lookup"}
    at = np.array([a for a, _ in labels])
    names = [want.get(k, "table") for _, k in labels]
    label = np.searchsorted(at, log.reads["addr"], "right") - 1
    assert [names[i] for i in label] == log.kinds.tolist()
    got = log.read_set()
    assert np.array_equal(got, orig) and summary["reads"] >= len(got) > 0
    trace = sidtrace.trace_psid(psid, FUZZ_FRAMES)
    assert np.array_equal(log.sid(), eventlog.flat(trace))


def _spans(tune):
    """The hand C's ``{symbol: original addresses}``."""
    return footprint.maps(tune, PSIDS[tune])[0]


def _dispatched(psid, frames, song, table, code):
    """Whether each play call read of a ``table`` byte in the original is followed, before
    the next, by a store of its value to a ``code`` cell."""
    pending, missed = [], []

    def observe(mpu, mem, log):
        def on_read(a):
            if len(log.calls) > 1:
                missed.extend(pending)
                pending[:] = [mem[a]]

        def on_write(_, v):
            if v in pending:
                pending.clear()

        cells = set(np.flatnonzero(code).tolist())
        reads = set(np.flatnonzero(table).tolist())
        eventlog._observe(  # pylint: disable=protected-access
            mpu, log, on_read, reads, on_write=on_write, writes=cells
        )

    sidtrace.trace_psid(psid, frames, song=song, observe=observe)
    return not missed + pending


@pytest.mark.slow
@pytest.mark.parametrize("tune", TUNES)
@pytest.mark.local_library
def test_hand(tune):  # pylint: disable=too-many-locals
    """Over the song the generated C's SID writes and song data reads are the original's
    under the translation's overrun rule (:func:`eventlog.run_tune`); those in the -O0 hand C's
    arrays (its SID writes the original's) are the hand C's play reads, but for the DISPATCH
    (the original stores the value to a code cell) and UNUSED (the C to a cell) bytes it never
    reads, the SWITCHED bytes only it reads, and for the reads the rule moves: those the
    reference under it and the plain original differ in (a read past a table reads its last
    entry)."""
    prg = ROOT / "tunes" / tune / "build" / "hand-O0.prg"
    if not (PSIDS[tune].exists() and prg.exists()):
        pytest.skip("needs `make` builds")
    psid = PSIDS[tune].read_bytes()
    song = sidtrace.default_song(psid)
    frames = 6000 if tune == "commando" else sidtrace.song_calls(psid, song, FIX)
    log, summary, orig, mask = eventlog.run_tune(psid, frames)
    writes, hand = eventlog.prg_reads(
        prg,
        frames,
        song,
        _spans(tune),
        mask,
        HAND_CYCLES,
        sid_model=sidtrace.header_model(psid),
    )
    ref, _, plain, _ = eventlog.reference(psid, frames, song, mask)
    assert writes == ref
    table, unused = np.zeros(0x10000, bool), np.zeros(0x10000, bool)
    for lo, hi in DISPATCH.get(tune, ()):
        table[lo:hi] = True
    for lo, hi in UNUSED.get(tune, ()):
        unused[lo:hi] = True
    code = np.zeros(0x10000, bool)
    code[summary["code_cells"]] = True
    if table.any():
        assert _dispatched(psid, frames, song, table, code)
    assert log.stored(np.ones(0x10000, bool))[unused[log.reads["addr"]]].all()
    table |= unused
    gen = log.read_set()
    assert np.isin(eventlog.keys(gen), eventlog.keys(orig)).all()
    held = np.zeros(0x10000, bool)
    for addrs in _spans(tune).values():
        held[list(addrs)] = True
    gen = gen[held[gen["addr"]] & ~table[gen["addr"]]]
    assert not table[hand["addr"]].any()
    switched = np.zeros(0x10000, bool)
    for lo, hi in SWITCHED.get(tune, ()):
        switched[lo:hi] = True
    assert not switched[gen["addr"]].any()
    hand = hand[~switched[hand["addr"]]]
    moved = [
        set(eventlog.keys(r[held[r["addr"]] & ~table[r["addr"]]], False).tolist())
        for r in (orig, plain)
    ]
    differ = set(eventlog.keys(gen, False).tolist()) ^ set(
        eventlog.keys(hand, False).tolist()
    )
    assert differ <= moved[0] ^ moved[1]


def test_main(tmp_path):
    """The CLI writes the event and summary files."""
    sid = tmp_path / "p.sid"
    sid.write_bytes(_fuzz("loop", 14, "direct")[0])
    out = tmp_path / "log"
    assert eventlog.main([str(sid), str(out), "--frames", "50"]) == 0
    events = [json.loads(l) for l in (out / "events.jsonl").read_text().splitlines()]
    assert events[0]["site"] is None and len(events) > 1
    assert {e["copy"] for e in events[1:]} == {None}
    assert all(
        e["region"].startswith("memory_") and e["offset"] >= 0 for e in events[1:]
    )
    summary = json.loads((out / "summary.json").read_text())
    assert summary["frames"] == 51 and summary["reads"] == len(events) - 1


def test_packed_backing_regions():
    """Use actual ABI offsets and the selected window, even for discontinuous lanes."""
    info = {
        "memory": {"b": (40, 64), "a": (12, 14), "c": (90, 93), "d": (23, 50)},
        "state": {"members": ["a", "b"]},
        "strides": {"b": 8},
        "indices": {"c": [90, 91, 93]},
        "windows": {"d": {0: (23, 32), 1: (41, 50)}},
    }
    assert eventlog.regions_of({}, "", eventlog.promoted_cells(info, 1)) == {
        "cgen_k": {0: 0},
        "mlir_state": {0: 12, 3: 40, 4: 48, 5: 56, 6: 64},
        "c": {0: 90, 2: 93},
        "d": {0: 41},
    }
