"""Integration checks for cursor recovery with generated headers."""

import pytest
from sidlifter.recovery.initial import rewrite


def test_cursor():
    """Use the generated header's basename for the typed C inventory."""
    source = """#include "example.h"
void cgen_play(void) {
  uint8_t i = pos[0];
  pos[0] = i + 1;
  sink = data[i];
}
"""
    header = "#include <stdint.h>\nstatic uint8_t pos[8], data[256], sink;\n"
    output, updated = rewrite(source, header, "example.h")
    assert "uint8_t i = pos[0]++;" in output
    assert header == updated


def test_header_basename():
    """Keep generated translation units isolated from parent directories."""
    with pytest.raises(ValueError):
        rewrite("", "", "../other.h")
