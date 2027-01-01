"""Only a wrapped target access may cross a state-specific storage origin."""

import subprocess

from sidlifter import (
    mos,
    moswindows,
    transliterate as tr,
)

SOURCE = """#include <stdint.h>
extern const uint16_t buffer_base;
extern const uint8_t buffer[];
uint8_t sample(uint16_t a) {
    return buffer[(uint16_t)(a - buffer_base)];
}
"""


def test_window_origin_lto(tmp_path):
    """The merged module computes a wrapping GEP and accesses only its final address."""
    units = {"use": SOURCE, "other": "void f(void) {}"}
    info = {
        "window_origins": {"buffer": "buffer_base"},
        "source_maps": {"use": {5: "site"}},
    }
    moswindows.apply(units, info)
    assert units["other"] == "void f(void) {}"
    code = units["use"]
    line = next(iter(info["source_maps"]["use"]))
    assert (
        "return GI_buffer[(uint16_t)(a - GI_buffer_base)]"
        in code.splitlines()[line - 1]
    )
    source = tmp_path / "use.c"
    obj, merged = tmp_path / "use.bc", tmp_path / "merged.bc"
    source.write_text(code)
    cc = mos.command()
    subprocess.run(
        [*cc, *tr.UNIT, *moswindows.flags(source), "-o", obj, source], check=True
    )
    subprocess.run([cc[0], *tr.MERGE, "-o", merged, obj], check=True)
    ir = subprocess.run(
        [cc[0], "-O0", "-S", "-emit-llvm", merged, "-o", "-"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout
    assert "getelementptr i8" in ir and "getelementptr inbounds" not in ir
    assert "ptrtoint (ptr @buffer to i16)" in ir
    assert "inttoptr i16" in ir


def test_no_shadowed_name(tmp_path):
    """A local variable bearing the alias name leaves the source unchanged."""
    source = tmp_path / "other.c"
    code = "unsigned GI_buffer;\n" + SOURCE
    units = {0: code}
    moswindows.apply(units, {"window_origins": {"buffer": "buffer_base"}})
    assert units[0] == code
    source.write_text(code)
    assert not moswindows.flags(source)
