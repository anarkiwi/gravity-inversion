"""Exercise decoder extraction on isolated byte-stream programs."""

import subprocess
import pytest
from sidlifter.recovery.decoders import transform

SOURCE = b"""#include <stdint.h>
uint8_t stream_pos_7[1], data[257], output;
static void tick(uint8_t i) {
  uint8_t cursor = stream_pos_7[i];
  uint16_t address = 0;
  uint8_t v = data[address + cursor];
  if (v & 1) ++cursor;
  stream_pos_7[i] = cursor + 1;
  output = data[(uint16_t)(address + (cursor + 1))];
}
"""
ROW = {
    "function": "tick",
    "load": 4,
    "store": 8,
    "reads": [6],
    "updates": [{"stride": 1}],
    "final_stride": 1,
}
REPORT = {"streams": [ROW], "shared": []}


def test_wide(tmp_path):
    """The stored position wraps but lookahead can read byte 256."""
    program = transform(SOURCE, REPORT)
    assert b"uint16_t decode_record_7" in program
    assert b"uint8_t tag =" in program
    binary = tmp_path / "boundary"
    main = b"""
int main(void){
    for (int start=0; start<256; ++start)
        for (int flag=0; flag<256; ++flag){
            for(int i=0;i<=256;++i) data[i]=i==256 ? 137 : i;
            data[start]=flag;
            stream_pos_7[0]=start;
            tick(0);
            int next=((start+(flag&1))&255)+1;
            if(stream_pos_7[0]!=(uint8_t)next || output!=data[next]) return 1;
        }
    return 0;
}
"""
    subprocess.run(
        ["gcc", "-O2", "-Wall", "-Werror", "-x", "c", "-", "-o", binary],
        input=program + main,
        check=True,
    )
    subprocess.run([binary], check=True, timeout=10)


def test_redirect():
    """Write back the redirected cursor from an outlined decoder."""
    row = {**ROW, "updates": [{"redirect": "data[cursor]"}]}
    source = (
        SOURCE.split(b"  output", maxsplit=1)[0].replace(
            b"++cursor", b"cursor = data[cursor]"
        )
        + b"}\n"
    )
    result = transform(source, {"streams": [row], "shared": []})
    assert b"stream_pos_7[i] = decode_redirected_record_7(i);" in result
    assert b"cursor = data[cursor]" in result


@pytest.mark.parametrize(
    "old,new",
    [
        (b"++cursor", b"return"),
        (b"++cursor", b"address++"),
        (b"uint16_t address", b"volatile uint16_t address"),
        (b"uint8_t i", b"uint8_t lane"),
        (b"cursor + 1))", b"cursor + 2))"),
        (b"cursor + 1;", b"cursor + 2;"),
        (b"cursor =", b"other ="),
        (b"output =", b"v ="),
        (b"++cursor", b"escape(&cursor)"),
        (b"stream_pos_7[i] =", b"stream_pos_7[0] ="),
        (b"output =", b"uint16_t next_pos ="),
    ],
)
def test_reject(old, new):
    """Open regions, escaped locals and uncertain lookaheads stay untouched."""
    source = SOURCE.replace(old, new)
    assert transform(source, REPORT) == source


def test_existing():
    """Retain an existing command consumer's boundary."""
    source = SOURCE.split(b"  output", maxsplit=1)[0] + b"}\nstatic void bump(void){}\n"
    row = {**ROW, "loop": {"paths": []}}
    report = {
        "streams": [row],
        "shared": [{"helpers": [{"function": "bump", "stride": 1, "resets": [{}]}]}],
    }
    result = transform(source, report)
    assert b"static void consume_commands(uint8_t lane)" in result
    assert b"reset_nested_and_advance_1_byte" in result
    assert b"static inline" not in result


def test_unrelated():
    """Preserve an unrelated lift byte for byte."""
    assert transform(SOURCE, {"shared": [], "streams": []}) == SOURCE
