"""Synthetic state and independent wraparound checks."""

import subprocess
from sidlifter.recovery import direct_voice
from sidlifter.recovery import voice_layout

HEADER = """#define O0_1 ((const uint8_t *)(B0 + 0))
#define O0_1_ORG 0
#define O0_2 ((const uint8_t *)(B0 + 1))
#define O0_2_ORG 0
"""
COMMON = b"""#include <stdint.h>
#include "lift.h"
uint8_t V0_f00[2] = {255,3};
uint8_t V0_f01[2] = {255,0};
"""
COMMAND = COMMON + b"""uint8_t B0[2]={11,22};
uint8_t S_A = 0;
uint8_t S_B = 0;
static inline void command_aa(int lane, const uint8_t *payload, uint16_t base, int origin, uint8_t *state) {
uint16_t prev= V0_f00[lane] | ((uint16_t)V0_f01[lane] << 8);
V0_f00[lane]=prev+1;
V0_f01[lane]=(prev+1)>>8;
*state=payload[(uint16_t)(1 + base - origin)];
}
int main(void){
command_aa(0,O0_1,65535,O0_1_ORG,&S_A);
command_aa(1,O0_2,65535,O0_2_ORG,&S_B);
return S_A!=11 || S_B!=22 || V0_f00[0] || V0_f01[0] || V0_f00[1]!=4 || V0_f01[1];
}
"""
DIRECT = COMMON + b"""static void step(uint8_t k){
V0_f00[k]++;
V0_f01[k]=k;
}
int main(void){step(0);step(1);return V0_f00[0] || V0_f01[0] || V0_f00[1]!=4 || V0_f01[1]!=1;}
"""


def execute(path):
    """Check the generated program's own state assertions."""
    exe = path.with_suffix(".bin")
    subprocess.run(["gcc", "-O2", "-Wall", "-Werror", path, "-o", exe], check=True)
    subprocess.run([exe], check=True)


def test_wrap(tmp_path):
    """Check field access, lane isolation and split word rollover."""
    data, _ = voice_layout.transform(COMMAND, HEADER)
    path = tmp_path / "lift.c"
    path.write_bytes(data)
    path.with_suffix(".h").write_text(HEADER, encoding="ascii")
    assert b"position_lo" in path.read_bytes()
    assert b"read_field(&" in path.read_bytes()
    execute(path)


def test_rejections():
    """Reject aliases, sparse indices and reassignment."""
    for old, new in [
        (b"(1,O", b"(2,O"),
        (b"(1,O", b"(S_A,O"),
        (b"uint16_t prev", b"lane++; uint16_t prev"),
        (b"B0", b"voices"),
    ]:
        assert not voice_layout.transform(COMMAND.replace(old, new), HEADER)[1]
    for old, new in [
        (b"step(1)", b"step(2)"),
        (b"V0_f00[k]++;", b"k++; V0_f00[k]++;"),
        (b"[2]", b"[3]"),
        (b"static ", b""),
    ]:
        assert not direct_voice.transform(DIRECT.replace(old, new))[1]


def test_direct(tmp_path):
    """Check direct lane bindings against a synthetic state update."""
    data, roles = direct_voice.transform(DIRECT)
    assert roles == {"step": ["V0_f00", "V0_f01"]}
    path = tmp_path / "lift.c"
    path.write_bytes(data)
    path.with_suffix(".h").write_text(HEADER, encoding="ascii")
    execute(path)
