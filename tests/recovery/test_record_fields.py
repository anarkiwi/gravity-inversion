"""Consumer evidence and rejected propagation for record field names."""

import pytest
from expanded_c import assert_expansion
from sidlifter.recovery.record_fields import rewrite

HEADER = """#include <stdint.h>
#define c0_record(a,i) data[(a)+(i)]
#define SID_RES_FILT 0xD417
extern uint8_t data[256], voice_frequency_lo[16];
void io_write(uint16_t a,uint8_t v);
"""
SOURCE = """#include "lift.h"
void update(uint16_t base, uint8_t lane){
  io_write(0xD400+lane, voice_frequency_lo[lane]);
  uint8_t v1=c0_record(base,0);
  switch(v1){
    case 1: io_write(0xD405+lane,c0_record(base,1));break;
    case 2: {
      uint8_t v2=c0_record(base,1);
      uint8_t v3=v2;
      voice_frequency_lo[lane]=v3;
      break;
    }
    case 3: io_write(SID_RES_FILT,c0_record(base,1));break;
    case 4: io_write(0xD418,c0_record(base,1)|3);break;
  }
}
"""


def test_variants(tmp_path):
    """Offset one has distinct consumers in each command."""
    source, header, stats = rewrite(SOURCE, HEADER)
    assert [s["role"] for s in stats["sites"]] == [
        "command_tag",
        "attack_decay",
        "frequency_lo",
        "resonance_routing",
        "mode_volume_bits",
    ]
    assert "switch(command_tag)" in source
    assert "read_attack_decay(base)" in source
    assert "voice_frequency_lo[lane]=frequency_lo_2" in source
    assert_expansion(tmp_path, (SOURCE, HEADER), (source, header, stats))


@pytest.mark.parametrize(
    "body",
    [
        "v1++;io_write(0xD405,v1);",
        "escape(&v1);io_write(0xD405,v1);",
        "io_write(0xD405,v1);io_write(0xD406,v1);",
        "io_write(0xD405+i,v1);",
        "io_write(0xD405,v1+1);",
        "io_write(0xD405,c0_record(base,i));",
        "io_write(0xd419,v1);",
        "io_write(dynamic,v1);",
        "voice_frequency_lo[i]+=v1;",
        "voice_frequency_lo[i]=other(base,1);",
    ],
)
def test_insufficient(body):
    """Require a fixed offset, unique stable byte and unambiguous role."""
    source = (
        "void f(uint16_t base,uint8_t i){uint8_t v1=c0_record(base,1);" + body + "}"
    )
    assert rewrite(source, HEADER)[:2] == (source, HEADER)


def test_mask_and_addend():
    """A partial stream cursor and a 16-bit addend have different uses."""
    source = """void f(uint16_t base){
    uint8_t v2=c0_record(base,3);
    stream2_pos[0]=v2&31;
    x=(((uint16_t)c0_record(base,2)<<8)|c0_record(base,1))+x;
    }"""
    roles = [s["role"] for s in rewrite(source, HEADER)[2]["sites"]]
    assert roles == ["stream2_position_bits", "addend_hi", "addend_lo"]
