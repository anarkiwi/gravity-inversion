"""The grammar of recovered names."""

import pytest

from sidlifter.recovery import spelling
from sidlifter.recovery.global_roles import anonymous, role_of
from sidlifter.recovery.routines import generated


def test_member():
    """A recovered column's layout, member and number; no other name has them."""
    assert spelling.member("rows1_value2") == ("rows1", "value", "2")
    assert spelling.member("rows1_freq_lo") == ("rows1", "freq_lo", "")
    assert not any(map(spelling.member, ("rows_value2", "rows1", "voice_pos", "x1_y")))


@pytest.mark.parametrize(
    "name,role",
    [
        ("voice_frequency_lo", "frequency_lo"),
        ("stored_control_bits_2", "control"),
        ("saved_control_3", "control"),
        ("control_x", None),
        ("other_control", None),
    ],
)
def test_recovered(name, role):
    """A role is found under its prefix, bits and number, and in no longer word."""
    assert spelling.recovered(name, {"frequency_lo", "control"}) == role


def test_position():
    """A position keeps the number that is its own and loses a copy's."""
    assert spelling.position("stored_stream1_pos_2_4") == "stream1_pos_2"
    assert spelling.position("stream1_pos_2") == "stream1_pos_2"
    assert spelling.position("rows2_pos_bits") == "rows2_pos"
    assert spelling.position("stream1_index") is None


def test_storage_names():
    """Names of an address or number alone say nothing of what they hold."""
    unnamed = ("S_1F", "V0_f13", "rv2", "state_b1_0c", "column_b1_0c")
    assert all(map(anonymous, unnamed))
    assert not any(map(anonymous, ("v1", "control", "S_x", "state_name", "state_b_xy")))
    assert spelling.record_reader("c0_record") and not spelling.record_reader("record")
    assert spelling.stream_position("stream_pos")
    assert not spelling.stream_position("stream1_index")


def test_roles():
    """Structural identities survive; helpers the lifter numbered are told from others."""
    assert role_of("read_rows1_col2_lo") == "rows1_col2_lo"
    assert role_of("voice_control") == "control" and role_of("speed") is None
    assert all(
        map(generated, ("f12", "f12_x", "cgen_play_update", "cgen_play_write_a"))
    )
    assert not any(map(generated, ("fx", "cgen_play", "cgen_play_updated")))
