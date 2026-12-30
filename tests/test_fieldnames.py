"""Certified aliases on overlapping indexed fields."""

import pytest
import fieldnames
import playerlayout


def test_proven_aliases():
    """Field pointers share storage and preserve the locations of their users."""
    units = {
        None: "extern uint8_t state[];\nstate[((uint16_t)(k + 2u))] = state[(v + 8u)];\n"
    }
    info = {
        "memory": {"state": (100, 110)},
        "source_maps": {None: {2: ['"tables:7"("0x1420")', '"tables:8"']}},
        "headers": {0: "", 1: ""},
        "slices": {7: (102, ((102, 104),)), 8: (108, ((108, 110),))},
        "layout": [{"name": "voice", "used": False}],
    }
    fieldnames.apply(units, info, [playerlayout.Table(102, 3, "voice")], set())
    assert units[None].endswith("voice[k] = state_at0008[v];\n")
    assert info["field_aliases"] == {
        "voice": ("state", 2),
        "state_at0008": ("state", 8),
    }
    assert info["layout"][0]["used"]
    assert "static uint8_t *const voice = state + 2u;" in units[None]
    assert list(info["source_maps"][None]) == [4]


@pytest.mark.parametrize(
    "expression",
    ["k + 65535u", "k - 2u", "k + 1u", "(uint8_t)(k + 2u)", "f() + 2u", "k"],
)
def test_reject_unproved_index(expression):
    """Keep unsupported subscripts in the original addressing form."""
    code = f"extern uint8_t state[];\nvalue = state[{expression}];"
    units = {None: code}
    info = {
        "memory": {"state": (100, 110)},
        "source_maps": {None: {2: ['"tables:7"']}},
        "slices": {7: (102, ((102, 104),))},
    }
    fieldnames.apply(units, info, [], set())
    assert units[None] == code
