"""Name unnamed locals and parameters of invented players."""

import pytest

from recovery import local_names, objects

PLAYER = """#include <stdint.h>
void io_write(uint16_t a, uint8_t v);
extern uint8_t notes[8], lengths[8], pitch_lo[96], pitch_hi[96], S_12[4];
extern uint8_t tempo;
static void emit(uint8_t v1, uint8_t v2);
static void emit(uint8_t v1, uint8_t v2) {
  io_write(0xD400 + v1, pitch_lo[v2]);
  io_write(0xD401 + v1, pitch_hi[v2]);
}
void play(void) {
  for (uint8_t v3 = 0; v3 < 3; v3 = v3 + 1) {
    uint8_t v4 = notes[v3];
    uint8_t v5 = v4 & 0x1F;
    uint8_t v6 = v4 >> 5;
    uint8_t v7 = S_12[v3];
    uint8_t v8 = v7 * 7;
    uint8_t v9;
    if (v6 == 0) {
      v9 = lengths[v3];
    } else {
      v9 = lengths[v3 + 1];
    }
    uint8_t v10 = tempo;
    while (v10 != 0) {
      v10 = v10 - 1;
    }
    uint16_t v11 = pitch_lo[v5] | ((uint16_t)pitch_hi[v5] << 8);
    uint8_t v12 = v11 >> 8;
    uint8_t v13 = v5 + v9;
    uint8_t v14 = v13 < v5;
    uint8_t v15 = ((v5 + v9) ^ v12) + 3;
    tempo = v9 + v12 + v14 + v15;
    emit(v8, v5);
  }
}
"""


def names(source, header=""):
    """Rewritten text and the per-function renames."""
    result, kept, stats = local_names.rewrite(source, header)
    assert kept == header
    return result, stats["locals"]


def test_definitions_and_uses(tmp_path):
    """Each name states one proven origin or one role shared by every use."""
    result, renamed = names(PLAYER)
    assert renamed["play"] == {
        "v3": "index",
        "v4": "notes_value",
        "v5": "notes_low5",
        "v6": "notes_div32",
        "v8": "register_offset",
        "v9": "lengths_value",
        "v10": "down_counter",
        "v11": "pitch_word",
        "v12": "pitch_word_hi",
        "v13": "notes_low5_plus_lengths",
    }
    assert renamed["emit"] == {"v1": "register_offset", "v2": "notes_low5"}
    assert "static void emit(uint8_t register_offset, uint8_t notes_low5);" in result
    assert "uint8_t v7 = S_12[index];" in result
    assert "uint8_t v15 = " in result and "uint8_t v14 = " in result
    pair = []
    for label, code in (("before", PLAYER), ("after", result)):
        path = tmp_path / label / "player.c"
        path.parent.mkdir()
        path.write_text(code, encoding="ascii")
        pair.append(objects.object_bytes(path, False))
    assert pair[0] == pair[1]


@pytest.mark.parametrize(
    "body,expected",
    [
        ("uint8_t v1 = volume & 0xF0; sink = v1 + 1;", {"v1": "volume_high4"}),
        ("uint8_t v1 = volume & 0x40; sink = v1 + 1;", {"v1": "volume_bit6"}),
        ("uint8_t v1 = volume & 0x3C; sink = v1 + 1;", {"v1": "volume_bits2_5"}),
        ("uint8_t v1 = volume & 0x5A; sink = v1 + 1;", {"v1": "volume_and_5A"}),
        ("uint8_t v1 = volume << 2; sink = v1 + 1;", {"v1": "volume_times4"}),
        ("uint8_t v1 = volume | 0x80; sink = v1 + 1;", {"v1": "volume_or_80"}),
        ("uint8_t v1 = volume - 3; sink = v1 + 1;", {"v1": "volume_minus3"}),
        ("uint8_t v1 = volume == 0; sink = v1 + 1;", {"v1": "volume_is_zero"}),
        ("uint8_t v1 = ~volume; sink = v1 + 1;", {"v1": "volume_inverted"}),
        ("uint8_t v1 = volume; sink = v1 + 1;", {"v1": "volume_value"}),
        ("uint8_t v1 = volume + (uint8_t)-(wave > 3); sink = v1 + 1;", {}),
        ("uint8_t v1 = volume - wave; sink = v1 + 1;", {"v1": "volume_minus_wave"}),
        ("uint8_t v1 = volume > wave; sink = v1 + 1;", {"v1": "volume_above_wave"}),
        ("uint8_t v1 = S_9 + 1; wave = v1;", {"v1": "new_wave"}),
        ("uint8_t v1 = S_9; wave = v1; volume = v1;", {}),
        ("uint8_t v1 = S_9; sink = wave & v1;", {"v1": "wave_mask"}),
        ("uint8_t v1 = S_9; wave = v1; sink = v1 << 1;", {"v1": "new_wave"}),
        ("uint8_t v1 = S_9; sink = table[v1] + (v1 >> 1);", {"v1": "table_index"}),
        ("uint8_t v1 = S_9; wave = v1; sink = table[v1];", {"v1": "new_wave"}),
        ("uint8_t v1 = S_9 ^ 1; wave = v1; volume = v1 >> 1;", {"v1": "new_wave"}),
        ("uint8_t v1 = S_9; sink = wave - v1;", {"v1": "wave_subtrahend"}),
        ("uint8_t v1 = S_9; sink = v1 - wave;", {}),
        ("uint8_t v1 = S_9; if (v1) { sink = table[v1 + 2]; }", {"v1": "table_index"}),
        ("uint8_t v1 = 3; while (v1) { v1--; sink++; }", {"v1": "down_counter"}),
        ("uint8_t v1 = 3; v1++; v1--; sink = v1 + 1;", {}),
        ("uint8_t v1 = volume; v1 = wave; sink = v1 + 1;", {}),
        (
            "uint8_t v1 = volume & 1; uint8_t v2 = v1; sink = v2 ^ 9;",
            {"v1": "volume_bit0", "v2": "volume_bit0_2"},
        ),
        (
            "uint8_t v1 = volume & 3; uint8_t v2 = v1 << 1; uint8_t v3 = v2 + 1;"
            " sink = v3 * 3;",
            {"v1": "volume_low2", "v2": "volume_low2_times2"},
        ),
        (
            "uint8_t v1 = volume + wave; uint8_t c2 = v1 < wave; sink = c2 + 2;",
            {"v1": "volume_plus_wave", "c2": "volume_plus_wave_carry"},
        ),
        (
            "uint8_t v1 = S_9; uint8_t *v2 = &v1; sink = table[v1] + *v2;",
            {},
        ),
    ],
)
def test_expressions(body, expected):
    """One operation over named operands, or one consumer role, or nothing."""
    source = (
        "#include <stdint.h>\nextern uint8_t volume, wave, sink, S_9, table[9];\n"
        f"void play(void) {{ {body} }}\n"
    )
    assert names(source)[1].get("play", {}) == expected


def test_copies_share_one_name():
    """Bindings joined by copies and bare arguments are named together."""
    source = """#include <stdint.h>
extern uint8_t sink, table[9], other[9];
static void leaf(uint8_t v1) { sink = table[v1]; }
static void middle(uint8_t v2) {
  uint8_t v3 = v2;
  leaf(v3);
  sink = other[v2];
}
void play(void) {
  middle(1);
  middle(2);
}
"""
    assert names(source)[1] == {
        "leaf": {"v1": "index"},
        "middle": {"v2": "index", "v3": "index_2"},
    }


def test_arguments_and_results():
    """A parameter takes the one name of its arguments; a call names its result."""
    header = "#define read_track(i) track_bytes[i]\n"
    source = """#include <stdint.h>
extern uint8_t sink, track_bytes[9], cursor, S_3;
static uint8_t scale(uint8_t v1) { return v1 << 1; }
static void store(uint8_t v2, uint8_t v3) {
  sink = v2 ^ v3;
}
static void (*hook)(uint8_t, uint8_t) = store;
void play(void) {
  uint8_t v4 = read_track(cursor);
  uint8_t v5 = scale(v4);
  uint8_t v6 = scale(read_track(cursor));
  store(v5, S_3);
  sink = v6;
}
"""
    result, renamed = names(source, header)
    assert renamed == {
        "scale": {"v1": "track_value"},
        "play": {
            "v4": "track_value",
            "v5": "scale_result",
            "v6": "new_sink",
        },
    }
    assert "static void store(uint8_t v2, uint8_t v3)" in result


def test_scope_collisions():
    """A name already visible in the function gets a suffix, another scope none."""
    source = """#include <stdint.h>
extern uint8_t sink, wave;
#define wave_value 3
void first(void) { uint8_t v1 = wave; sink = v1 + wave_value; }
void second(void) { uint8_t wave_low2 = 1; uint8_t v1 = wave & 3; sink = v1 + wave_low2; }
void third(void) { uint8_t v1 = wave & 3; sink = v1 + 1; }
"""
    assert names(source)[1] == {
        "first": {"v1": "wave_value_2"},
        "second": {"v1": "wave_low2_2"},
        "third": {"v1": "wave_low2"},
    }


def test_defaults_and_shared_storage():
    """One literal default is stated; reads of related tables share their stem."""
    source = """#include <stdint.h>
extern uint8_t sink, flag, track_lo[9], track_hi[9], wave[9];
void play(void) {
  uint8_t v1 = 0;
  uint8_t v2;
  uint8_t v3 = 2;
  uint8_t v4;
  if (flag) { v1 = wave[1]; v2 = track_lo[1]; v3 = 3; v4 = wave[2]; }
  else { v2 = track_hi[1]; v3 = wave[3]; v4 = track_lo[2]; }
  sink = (v1 ^ v2) + (v3 ^ v4);
}
"""
    assert names(source)[1] == {"play": {"v1": "wave_value_or_0", "v2": "track_value"}}
