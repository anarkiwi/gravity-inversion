"""Tests for sidlifter/accessors.py: what a metric counts for the accessors of generated C."""

import json

import pytest
from c_clearly.census import census

from sidlifter import archive_access as lookaside
from sidlifter import accessors

HEADER = """#include <stdint.h>
extern uint8_t pw_lo[3], pw_hi[3], R0[64];
#define R0_ORG 0x1000
"""
MACROS = "\n".join(lookaside.MACROS.values()) + "\n"
INFO = {
    "objects": {n: {"address": 0, "state": True} for n in ("pw_lo", "pw_hi")},
    "state_moves": {"cells": {}},
    "state": {"vars": {}},
    "words": {"pw": ["pw_lo", "pw_hi"]},
}


def write(root, statement, macros=MACROS):
    """A lift in ``root`` of one function holding ``statement``."""
    path = root / "lift.c"
    path.write_text(
        f'#include "lift.h"\nvoid f(uint8_t i, uint16_t x) {{\n  {statement}\n}}\n',
        encoding="ascii",
    )
    path.with_suffix(".h").write_text(HEADER + macros, encoding="ascii")
    return path


def counts(path):
    """The cognitive complexity, statements and locals of ``path``."""
    got = census(path, [path.parent])
    return {
        name: sum(getattr(got, name).values())
        for name in ("complexity", "statements", "locals")
    }


def test_every_accessor_has_one_typed_form():
    """The forms are those of the lifter's own list, each defining the name it is under."""
    assert accessors.TYPED.keys() == lookaside.MACROS.keys()
    assert set(accessors.defined(MACROS)) == lookaside.MACROS.keys()
    for name, form in accessors.TYPED.items():
        assert form.startswith(f"#define {name}(")


@pytest.mark.parametrize(
    "macros",
    [
        MACROS.replace("w##_lo[i]))", "w##_lo[i] + (i > 2 ? 1 : 0)))"),
        MACROS + "#undef word\n#define word(w, i) w##_lo[i]\n",
        "",
    ],
)
def test_a_macro_of_another_body_stays_expanded(macros):
    """Neither a changed body, a later definition nor an absent one is an accessor."""
    assert lookaside.READ not in accessors.defined(macros)
    assert "#undef word\n#define word(w, i) (*" not in accessors.typed(macros)


def test_layout_of_a_definition_is_free():
    """A formatter's line breaks change no accessor."""
    wrapped = MACROS.replace("do { ", "do {            \\\n    ")
    assert set(accessors.defined(wrapped)) == lookaside.MACROS.keys()


def test_a_write_is_one_statement(tmp_path):
    """A word written is one statement with no local or loop of its own, as spelled out it is
    two."""
    path = write(tmp_path, "word_set(pw, i, x);")
    raw, typed = counts(path), counts(accessors.copy_typed(path, tmp_path / "t"))
    spelled = counts(accessors.copy_bytes(path, tmp_path / "b", INFO))
    assert typed["locals"] == spelled["locals"] < raw["locals"]
    assert typed["complexity"] == 0 < raw["complexity"]
    assert spelled["statements"] == typed["statements"] + 1


def test_operands_count_in_full(tmp_path):
    """What an accessor is given costs what it costs outside one."""
    nested = "x = word(pw, i ? (x > 4 ? 1 : 2) : 0);"
    path = accessors.copy_typed(write(tmp_path, nested), tmp_path / "t")
    simple = accessors.copy_typed(write(tmp_path, "x = word(pw, i);"), tmp_path / "s")
    assert counts(path)["complexity"] > counts(simple)["complexity"]


def test_c_without_accessors_is_unchanged(tmp_path):
    """Both views of a lift without accessors are the lift."""
    path = write(tmp_path, "pw_lo[i] = x;", macros="")
    for copy in (
        accessors.copy_typed(path, tmp_path / "t"),
        accessors.copy_bytes(path, tmp_path / "b", {}),
    ):
        for name in ("lift.c", "lift.h"):
            assert (
                copy.with_name(name).read_bytes() == path.with_name(name).read_bytes()
            )


def test_places_and_views_of_a_lift(tmp_path):
    """A lift's bytes keep its lines, every name in them is placed at its spelling, and its
    recorded table reads are all found."""
    path, info = write(tmp_path, "x = word(pw, i);"), INFO
    c = path.read_text(encoding="utf-8")
    text = accessors.bytewise(c, info)
    assert text.count("\n") == c.count("\n")
    assert not any(f"{name}(" in text for name in lookaside.MACROS)
    lines, moved = c.split("\n"), accessors.places(c, info)
    for (line, column, name), (at, start) in moved.items():
        assert text.split("\n")[line - 1][column - 1 :].startswith(name)
        spelled = lines[at - 1][start - 1 :]
        assert spelled.startswith((name, *(f"{m}(" for m in lookaside.MACROS)))
    found = {(*at, name) for (_, _, name), at in moved.items()}
    assert {(3, 7, "pw_lo"), (3, 7, "pw_hi")} <= found


def test_a_row_is_placed_at_its_accessor():
    """A row's field is a byte of its array, found at the row's accessor."""
    rows = {"row0": {"array": "table0", "offset": 2, "stride": 8}}
    c = "x = 1;\ny = row0(v)->f05 + table0[i];\n"
    moved = accessors.places(c, INFO | {"rows": rows})
    text = accessors.bytewise(c, INFO | {"rows": rows}).split("\n")[1]
    first, second = text.index("table0"), text.rindex("table0")
    assert moved[2, first + 1, "table0"] == (2, 5) and first < second
    assert moved[2, second + 1, "table0"] == (2, c.split("\n")[1].index("table0") + 1)


def test_state_and_beside(tmp_path):
    """The state arrays are the lift's own, none known without its list."""
    path = tmp_path / "lift.c"
    assert accessors.beside(path) is None and accessors.state(None) is None
    (tmp_path / "info.json").write_text(json.dumps(INFO), encoding="ascii")
    assert accessors.state(accessors.beside(path)) == {"pw_lo", "pw_hi"}


def test_packed_state_and_relocatable_singletons():
    """Scalarized storage has no subscript, but a one-byte relocatable array does."""
    info = {"memory": {"byte": (1, 1), "field": (2, 7)}}
    assert accessors.state(info) == {"byte", "field"}
    info["state"] = {"vars": {"byte": 1}}
    assert accessors.state(info) == {"field"}
