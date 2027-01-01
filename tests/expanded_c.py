"""Preprocessor equivalence checks for C and header rewrites."""

from sidlifter.recovery.check_layout_c import fingerprint

BYTE_ARRAYS = """#include <stdint.h>
#define C0_LEN 256
extern uint8_t C0[C0_LEN];
#define array1 (C0 + 4)
#define array2 (C0 + 12)
#define array3 (C0 + 20)
"""


def assert_expansion(folder, original, rewritten, host=False):
    """Compare declaration and expression trees modulo recorded local bindings."""
    path = folder / "lift.c"

    def digest(source, header, bindings):
        path.write_text(source, encoding="ascii")
        path.with_suffix(".h").write_text(header, encoding="ascii")
        return fingerprint(path, bindings, host)

    source, header, stats = rewritten
    assert digest(*original, {}) == digest(source, header, stats["locals"])
