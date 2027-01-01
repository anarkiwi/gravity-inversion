"""Value sets of byte variables that hold one definition."""

from sidlifter.recovery.traversal import field, parse, text
from sidlifter.recovery.valuesets import EVERY, ValueSets

SOURCE = b"""
static void voice(uint8_t x, uint8_t y) {
  cell[(uint8_t)(BASE + x)] = y;
  if ((int8_t)(x - 7) >= 0) {
    voice(x - 7, y);
  }
}
static void entered(uint8_t x) {
  if (x > 3) {
    return;
  }
  cell[(uint8_t)(250 + x)] = 1;
again:
  cell[(uint8_t)(251 + x)] = 2;
  if (x != 0) {
  inside:
    cell[(uint8_t)(252 + x)] = 3;
  }
}
static void counted(uint8_t x) {
  uint8_t half = x >> 1;
  uint8_t moving = x;
  moving = moving + 1;
  cell[(uint8_t)(180 + half)] = cell[(uint8_t)(1 + moving)];
  switch (x) {
  case 9:
    if (x != 9) {
    case 8:
      cell[(uint8_t)(249 + x)] = 4;
    }
  }
}
void play(uint8_t a) {
  voice(14, a);
  entered(a);
  counted(a & 0x7F);
  cell[(uint8_t)(1 + a)] = 0;
}
"""


def casts(name):
    """Each byte conversion of one function with its verdict, by operand."""
    funcs = parse(SOURCE)[1]
    ranges = ValueSets(funcs, {"BASE": 0xF0})
    return {
        text(field(node, "value")): ranges.exact(funcs[name], node)
        for node in funcs[name].nodes["cast_expression"]
        if text(field(node, "type")) == "uint8_t"
    }, ranges


def test_parameters_follow_guarded_recursion():
    """Arguments grow a parameter's set only through the guards they pass."""
    found, ranges = casts("voice")
    assert ranges.params["voice", "x"] == {0, 7, 14}
    assert found["(BASE + x)"] is True
    assert ("voice", "y") not in ranges.params or ranges.params["voice", "y"] == EVERY


def test_guards_bound_only_regions_entered_at_their_start():
    """An early exit bounds what follows until a label lets control in."""
    found, _ = casts("entered")
    assert found == {"(250 + x)": True, "(251 + x)": False, "(252 + x)": False}


def test_definitions_and_stores():
    """A definition is followed, a stored variable and an outer case are not."""
    found, ranges = casts("counted")
    assert ranges.params["counted", "x"] == frozenset(range(128))
    assert found == {"(180 + half)": True, "(1 + moving)": False, "(249 + x)": False}
    assert casts("play")[0] == {"(1 + a)": False}
