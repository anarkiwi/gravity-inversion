"""Tracker names preserve the identity of each generated allocation."""

import ctypes
import subprocess

import pytest
from deity_informant.cgen import harness
from jennings import dasm
from pypsid import write_psid

from sidlifter import (
    accessors,
    runscope,
    transliterate,
    mosviews,
)
from sidlifter.playerlayout import Table
from sidlifter import playernames


def test_packed_lanes():
    """Only matching low/high elements with the same index form a word."""
    tables = [
        Table(1, 3, "ptr_lo", 4, points="stream"),
        Table(2, 3, "ptr_hi", 4, points="stream"),
        Table(100, 20, "stream"),
        Table(150, 2, "i"),
    ]
    info = {
        "memory": {
            "ptr_lo": (1, 9),
            "ptr_hi": (2, 10),
            "stream": (100, 119),
            "d": (150, 151),
        },
        "strides": {"ptr_lo": 4, "ptr_hi": 4},
        "headers": {0: "uint8_t ptr_lo[3], ptr_hi[3], stream[20], d[2];\n"},
        "state": {"fields": {"ptr_lo": [1, 5, 9]}},
    }
    code = """int play(int i, int j) {
return word_join(ptr_lo[i], ptr_hi[i]) + word_join(ptr_lo[i], ptr_hi[j])
    + stream[(uint16_t)(j - 100u)] + d[i];
}
"""
    result = playernames.apply(tables, code, info)
    assert "word(ptr, i)" in result and "word_join(ptr_lo[i], ptr_hi[j])" in result
    assert "data_at(stream, j)" in result and "d[i]" in result
    assert result.count("\n") == code.count("\n")
    assert info["state"]["fields"]["ptr_lo"] == [1, 5, 9]
    assert "ptr_hi[i]" in accessors.bytewise(result, info)
    assert "word_of" in accessors.typed(info["headers"][0])


def _player(source):
    program = dasm.assemble(source, origin=0x1000)
    return (
        write_psid(
            load=program.origin,
            init=program.labels["init"],
            play=program.labels["play"],
            image=bytes(program.code),
        ),
        program.labels,
    )


@pytest.mark.parametrize("split", [False, True])
def test_provider_names_and_bus_cycles(tmp_path, split, monkeypatch):
    """Keep DI's register macros and issue both writes of a read-modify-write."""
    psid, labels = _player("""
        init: RTS
        play: INC marker
        LDA marker
        STA $D400
        LDX #0
        STA $DC0D,X
        INC $D404
        RTS
        marker: .byte 1
        """)
    marker = labels["marker"]
    monkeypatch.setattr(
        transliterate.playerlayout, "layout", lambda _: [Table(marker, 1, "stage")]
    )
    code, header, info = transliterate.transliterate(
        psid, "gen.h", split=split, synthetic=False, scope=runscope.Asked(calls=3)
    )
    assert info["memory"] == {"stage": (marker, marker)}
    assert set(info["layout"]["storage"].values()) == {"stage"}
    play = code["gen_play.c"] if split else code
    assert "#define io_bus_read io_read" in play
    assert "io_bus_read(CIA1_ICR)" in play
    assert "#define io_bus_write io_write" in play
    assert "io_bus_write(SID_V_CTRL0," in play
    assert "io_write(SID_V_FREQ_LO0," in play
    paths = transliterate.write(tmp_path, code, header, "gen.h", annotate=False)
    driver = tmp_path / "test.c"
    driver.write_text(
        """
        #include <assert.h>
        #include "driver.h"
        static unsigned n;
        uint8_t io_read(uint16_t a) {
            assert((n == 1 && a == 0xdc0d) || (n == 3 && a == 0xd404));
            ++n;
            return 6;
        }
        void io_write(uint16_t a, uint8_t v) {
            static const int expected[] = {2, -1, 2, -1, 6, 7};
            assert(n < 6 && v == expected[n]);
            assert(a == (n == 0 ? 0xd400 : n == 2 ? 0xdc0d : 0xd404));
            ++n;
        }
        int main(void) { tune_init(0); tune_play(); assert(n == 6); }
        """,
        encoding="utf8",
    )
    exe = tmp_path / "run"
    subprocess.run(
        ["gcc", "-DCGEN_HOST", "-Isidlifter/c64", *paths, driver, "-o", exe], check=True
    )
    subprocess.run([exe], check=True)


@pytest.mark.parametrize("middle", [7, 8])
def test_sid_voice_arguments_keep_the_offset(tmp_path, middle):
    """A byte offset can select a SID voice and also supply the data being written."""
    psid, _ = _player(f"""init: rts
play:   ldx #0
        jsr send
        ldx #{middle}
        jsr send
        ldx #14
        jsr send
        rts
send:   txa
        sta $d400,x
        eor #15
        sta $d401,x
        rts
""")
    code, header, _ = transliterate.transliterate(
        psid, "gen.h", synthetic=False, scope=runscope.Asked(calls=3)
    )
    for half in ("LO", "HI"):
        assert (f"io_write(SID_V_FREQ_{half}(voice)," in code) == (middle == 7)
    lib = harness.build(
        transliterate.write(tmp_path, code, header, "gen.h", annotate=False),
        tmp_path / "player.so",
        flags=(*harness.CFLAGS, "-DCGEN_HOST", f"-I{transliterate.DRIVER}"),
    )
    lib.tune_init(0)
    lib.tune_play()
    assert ctypes.c_uint32.in_dll(lib, "logn").value == 6
    addresses = (ctypes.c_uint16 * 6).in_dll(lib, "loga")
    values = (ctypes.c_uint8 * 6).in_dll(lib, "logv")
    expected = [
        (0xD400 + offset + lane, offset ^ (15 * lane))
        for offset in (0, middle, 14)
        for lane in (0, 1)
    ]
    assert list(zip(addresses, values, strict=True)) == expected


def test_interleaved_word_store():
    """The physical word and both source PCs remain available to the byte view."""
    info = {
        "headers": {0: "uint8_t a[3], b[3];\n"},
        "source_maps": {None: {2: ("low",), 3: ("high",)}},
        "strides": {"a": 2, "b": 2},
        "memory": {"a": (20, 24), "b": (21, 25)},
    }
    source = """void f(unsigned i, unsigned x) {
    a[i] = x;
    b[i] = (((uint16_t)(x >> 8)));
    a[i] = x;
    b[i+1] = x >> 8;
}
"""
    code = playernames.apply((), source, info)
    assert "word_set(word_0014, i, x);" in code
    assert code.count("\n") == source.count("\n")
    assert "b[i+1] = x >> 8" in code
    assert info["source_maps"][None] == {2: ("low", "high")}
    assert "word_0014_hi[i] = x >> 8" in accessors.bytewise(code, info)


def test_mos_indexed_origins():
    """Only the exact wrapped access can be folded into an address relocation."""
    code = """static uint8_t read_buffer_at(uint16_t, uint16_t);
static void store_buffer_at(uint16_t, uint16_t, uint8_t);
static uint8_t read_buffer_at(uint16_t mlir_arg0, uint16_t mlir_arg1) {
#line 1 "runtime"
    return buffer[((uint16_t)(((unsigned)mlir_arg0 + mlir_arg1) - 932u))];
}
static void store_buffer_at(uint16_t mlir_arg0, uint16_t mlir_arg1, uint8_t mlir_arg2) {
    buffer[((uint16_t)(((unsigned)mlir_arg0 + mlir_arg1) - 932u))] = mlir_arg2;
}
"""
    maps = {"a": {5: ("load",), 8: ("store",)}}
    units = {"a": code}
    info = {"memory": {"buffer": (931, 1024)}, "source_maps": maps}
    mosviews.apply(units, info)
    assert units["a"] == code
    info["memory"]["buffer"] = (932, 1024)
    mosviews.apply(units, info)
    assert "#define read_buffer_at(a,i)" in units["a"]
    assert "#if defined(__mos__) && defined(GI_WRAP_POINTER)" in units["a"]
    assert "(uint16_t)(a)))[(uint16_t)(i)]" in units["a"]
    assert "#define store_buffer_at(a,i,v)" in units["a"]
    assert [units["a"].splitlines()[n - 1] for n in maps["a"]] == [
        code.splitlines()[i] for i in (4, 7)
    ]


def test_named_mos_helpers():
    """Bind the parameters of generated word and memory helpers, including suffixes."""
    code = """static uint16_t word_join(uint8_t, uint8_t);
static uint8_t read_buffer_at(uint16_t, uint16_t);
static void store_buffer_at(uint16_t, uint16_t, uint8_t);
static uint16_t word_join(uint8_t low, uint8_t high) {
    return (uint16_t)((unsigned)high << 8) | low;
}
static uint8_t read_buffer_at(uint16_t base, uint16_t position) {
    return mlir_state.buffer[(uint16_t)((unsigned)base + position - 932u)];
}
static void store_buffer_at(uint16_t base_1, uint16_t position, uint8_t value) {
    mlir_state.buffer[(uint16_t)((unsigned)base_1 + position - 932u)] = value;
}
"""
    info = {
        "memory": {"buffer": (932, 1024)},
        "state": {"members": ["buffer"]},
        "source_maps": {"a": {}},
        "headers": {0: ""},
    }
    altered = code.replace("<< 8", "<< 7").replace("+ position", "+ 1")
    units = {"a": altered}
    mosviews.apply(units, info)
    assert units["a"] == altered
    units["a"] = code
    mosviews.apply(units, info, header="gen.h")
    assert "#define word_join(l,h)" in units["a"]
    assert "#define read_buffer_at(a,i)" in units["a"]
    assert "#define store_buffer_at(a,i,v)" in units["a"]
    assert "(uintptr_t)(mlir_state.buffer) - GI_ORIGIN_buffer" in units["a"]
    assert "#define GI_ORIGIN_buffer 932u" in info["headers"][0]


def test_single_evaluation_of_word_update():
    """Reading the destination word must happen once before either store."""
    source = """void step(int i) {
    uint16_t temp = word(pos, i) + next();
    pos_lo[i] = temp;
    pos_hi[i] = temp >> 8;
}
"""
    info = {
        "headers": {0: ""},
        "source_maps": {None: {2: ("init",), 3: ("low",), 4: ("high",)}},
    }
    code = playernames.wordstores.apply(source, info)
    assert "word_set(pos, i, word(pos, i) + next());" in code
    assert info["source_maps"][None] == {2: ("init", "low", "high")}
    expanded = accessors.bytewise(code, info)
    assert expanded.count("next()") == 1
    assert "pos_lo[i] = pos_x; pos_hi[i] = pos_x >> 8;" in expanded
    live = source.replace("\n}", "\n    use(temp);\n}")
    assert "uint16_t temp =" in playernames.wordstores.apply(live, info)


def test_nested_shared_tails():
    """Only shared helpers calling another shared helper form a dispatch boundary."""
    code = """static void mlir_f1_part0(void) {
    work();
}
static void mlir_f1_part1(void) {
    mlir_f1_part0();
}
static inline void mlir_f1_part2(void) {
    mlir_f1_part1();
}
static void mlir_f1_part3(uint16_t addr) {
    work(addr);
    mlir_f1_part0();
}
"""
    units = {None: code}
    maps = {None: {5: ("parent",)}}
    mosviews.apply(units, {"source_maps": maps, "memory": {}})
    assert "GI_SHARED void mlir_f1_part1" in units[None]
    assert "static void mlir_f1_part0" in units[None]
    assert "GI_INLINE void mlir_f1_part2" in units[None]
    assert "static void mlir_f1_part3" in units[None]
    assert (
        units[None].splitlines()[next(iter(maps[None])) - 1] == "    mlir_f1_part0();"
    )


def test_grouped_state_word_store():
    """The word macro must write both backing state arrays through their aliases."""
    info = {
        "memory": {"a": (40, 44), "b": (41, 45)},
        "strides": {"a": 2, "b": 2},
        "headers": {0: "struct { uint8_t a[3], b[3]; } mlir_state;\n"},
        "state": {"members": ("a", "b")},
        "source_maps": {None: {}},
    }
    source = """void step(int i, uint16_t x) {
    mlir_state.a[i] = x;
    mlir_state.b[i] = x >> 8;
}
"""
    out = playernames.apply((), source, info)
    assert "word_set(word_0028, i, x)" in out
    assert "word_0028_hi[i] = x >> 8" in accessors.bytewise(out, info)
    for half, physical in (("lo", "a"), ("hi", "b")):
        assert f"*const word_0028_{half} = mlir_state.{physical};" in info["headers"][0]


def test_grouped_read_only_word():
    """Only stable selectors on the certified owner can borrow the word alias."""
    info = {
        "memory": {"ptr_lo": (1, 3), "ptr_hi": (4, 6)},
        "headers": {0: "struct { uint8_t ptr_lo[3], ptr_hi[3]; } mlir_state;\n"},
        "state": {"members": ("ptr_lo", "ptr_hi")},
    }
    source = """void step(int i) {
    read(word_join(mlir_state.ptr_lo[i], mlir_state.ptr_hi[i]));
    read(word_join(other.ptr_lo[i], mlir_state.ptr_hi[i]));
}
"""
    out = playernames.apply((), source, info)
    assert "read(word(ptr, i));" in out
    assert "word_join(other.ptr_lo[i], mlir_state.ptr_hi[i])" in out
    assert "word_set" not in info["headers"][0]
    for half in ("lo", "hi"):
        assert (
            info["headers"][0].count(f"*const ptr_{half} = mlir_state.ptr_{half};") == 1
        )
