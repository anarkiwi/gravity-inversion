"""Tracker names preserve the identity of each generated allocation."""

import accessors
import mosviews
from playerlayout import Table
import playernames


def test_packed_lanes(monkeypatch):
    """Only matching low/high elements with the same index form a word."""
    tables = [
        Table(1, 3, "ptr_lo", 4, points="stream"),
        Table(2, 3, "ptr_hi", 4, points="stream"),
        Table(100, 20, "stream"),
        Table(150, 2, "i"),
    ]
    monkeypatch.setattr(playernames.playerlayout, "layout", lambda _: tables)
    info = {
        "memory": {"a": (1, 9), "b": (2, 10), "c": (100, 119), "d": (150, 151)},
        "strides": {"a": 4, "b": 4},
        "headers": {0: "uint8_t a[3], b[3], c[20], d[2];\n"},
        "state": {"fields": {"a": [1, 5, 9]}},
    }
    code = """int play(int i, int j) {
return word_join(a[i], b[i]) + word_join(a[i], b[j]) + c[(uint16_t)(j - 100u)] + d[i];
}
"""
    result = playernames.apply(b"", code, info)
    assert "word(ptr, i)" in result and "word_join(ptr_lo[i], ptr_hi[j])" in result
    assert "data_at(stream, j)" in result and "d[i]" in result
    assert result.count("\n") == code.count("\n")
    assert info["state"]["fields"]["ptr_lo"] == [1, 5, 9]
    assert "ptr_hi[i]" in accessors.bytewise(result, info)
    assert "word_of" in accessors.typed(info["headers"][0])


def test_split_storage(monkeypatch):
    """A sparse allocation and a state-specific window cannot borrow a dense name."""
    monkeypatch.setattr(
        playernames.playerlayout, "layout", lambda _: [Table(1, 10, "buf")]
    )
    info = {
        "memory": {"a": (1, 10), "b": (1, 8), "c": (1, 4)},
        "indices": {"a": (1, 10)},
        "windows": {"b": {0: (1, 8)}},
        "headers": {0: "extern unsigned c[4];"},
    }
    code = playernames.apply(
        b"", {"unit.c": "void f(void) { a[0] = b[1] + c[2]; }"}, info
    )
    assert "a[0] = b[1] + buf[2]" in code["unit.c"]
    assert "buf[4]" in info["headers"][0]


def test_bus_addresses(monkeypatch):
    """Only device operands have register semantics."""
    monkeypatch.setattr(playernames.playerlayout, "layout", lambda _: None)
    info = {"headers": {1: "", 2: ""}}
    code = "void f(void) { io_write(54277u, 54277u); io_write(i + 54272u, io_read(54299u)); }"
    result = playernames.apply(b"", code, info)
    assert "io_write(SID_V_AD_0, 54277u)" in result
    assert "i + SID_V_FREQ_LO_0" in result
    assert info["headers"][1] == info["headers"][2]
    assert "#define SID_V_AD_0 0xD405u" in info["headers"][1]


def test_interleaved_word_store(monkeypatch):
    """The physical word and both source PCs remain available to the byte view."""
    monkeypatch.setattr(playernames.playerlayout, "layout", lambda _: None)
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
    code = playernames.apply(b"", source, info)
    assert "word_set(word_0014, i, x);" in code
    assert code.count("\n") == source.count("\n")
    assert "word_0014_hi[i+1] = x >> 8" in code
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


def test_grouped_state_word_store(monkeypatch):
    """The word macro must write both backing state arrays through their aliases."""
    monkeypatch.setattr(playernames.playerlayout, "layout", lambda _: ())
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
    out = playernames.apply(None, source, info)
    assert "word_set(word_0028, i, x)" in out
    for half in ("lo", "hi"):
        assert (
            f"*const word_0028_{half} = mlir_state.word_0028_{half};"
            in info["headers"][0]
        )


def test_grouped_read_only_word(monkeypatch):
    """Only stable selectors on the certified owner can borrow the word alias."""
    monkeypatch.setattr(playernames.playerlayout, "layout", lambda _: ())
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
    out = playernames.apply(None, source, info)
    assert "read(word(ptr, i));" in out
    assert "word_join(other.ptr_lo[i], mlir_state.ptr_hi[i])" in out
    assert "word_set" not in info["headers"][0]
    for half in ("lo", "hi"):
        assert (
            info["headers"][0].count(f"*const ptr_{half} = mlir_state.ptr_{half};") == 1
        )
