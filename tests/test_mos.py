"""The flags of the C64 builds (sidlifter/c64/mos.cfg, sidlifter/mos.py)."""

import subprocess

from sidlifter import mos
from sidlifter.sidtrace import load_elf

SUM = """#include <stdint.h>
volatile uint8_t out, n;
uint16_t k;
int main(void) {
  uint8_t count = n;
  uint16_t sum = 0;
  for (uint8_t i = 0; i < count; i++)
    sum += k;
  out = sum;
  out = sum >> 8;
  k++;
  return 0;
}
"""


def test_a_loop_s_sum_is_not_made_a_product(tmp_path):
    """The loop calls no multiplication, where without the flags it does."""
    source = tmp_path / "sum.c"
    source.write_text(SUM, encoding="ascii")
    plain = [mos.command()[0], "-Os"]
    for name, command in (("plain", plain), ("mos", mos.command("-Werror"))):
        prg = tmp_path / f"{name}.prg"
        subprocess.run([*command, "-fno-lto", "-o", prg, source], check=True)
        _, symbols = load_elf(f"{prg}.elf")
        assert ("__mulhi3" in symbols) == (name == "plain")


def test_the_compiler_and_the_linker_take_the_flags(tmp_path):
    """Both stages optimize: a unit as it is compiled, the whole program as it is linked."""
    source = tmp_path / "sum.c"
    source.write_text(SUM, encoding="ascii")
    command = mos.command("-###", "-o", tmp_path / "sum.prg", source)
    shown = subprocess.run(command, check=True, capture_output=True, text=True).stderr
    stages = [line for line in shown.splitlines() if line.startswith(' "')]
    assert len(stages) >= 2
    for stage in stages[0], stages[-1]:
        assert '"-mllvm" "-replexitval=never"' in stage
