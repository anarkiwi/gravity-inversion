"""Independent checks of field labels and structural scoring."""

import json
import pytest
from sidlifter.recovery import freeze_layout
from sidlifter.recovery.layout_oracle import (
    declarations,
    inventory,
    load,
    memberships,
    ordered_pairs,
    score,
)


def test_projection():
    """A merged group asserts cross-links, while fragments lose known links."""
    truth = [["a", "b", "c"], ["d", "e"], ["solo"]]
    huge = memberships(truth, [["a", "b", "c", "d", "e", "solo", "unknown"]])
    assert (huge["tp"], huge["fp"], huge["fn"]) == (4, 6, 0)
    assert huge["exact"]["tp"] == 0
    assert huge["unlabelled"] == ["solo", "unknown"]
    fragments = memberships(
        truth, [["a", "b"], ["b", "c"], ["b", "c"], ["e", "d", "unknown"]]
    )
    assert fragments["missing"] == [("a", "c")]
    assert fragments["exact"]["tp"] == 1
    assert fragments["fp"] == 0
    assert fragments["recall"] == 0.75


def test_precision():
    """Out-of-scope predictions are unlabelled, including non-address pairs."""
    cursors = inventory(["p"], ["p", "counter", "tmp"], ["counter", "p"])
    assert cursors["precision"] == 0.5
    assert cursors["unlabelled"] == ["tmp"]
    pairs = ordered_pairs([["lo", "hi"]], [["hi", "lo"], ["x", "y"]])
    assert pairs["precision"] == 0
    assert pairs["missing"] == [("lo", "hi")]
    assert pairs["unlabelled"] == [("x", "y")]


def test_declarations():
    """A size mismatch is one incorrect type even when its origin is unknown."""
    truth = {"x": {"count": 8, "origin": None}, "y": {"writable": False}}
    found = {
        "x": {"count": 12, "origin": 5},
        "y": {"writable": False},
        "z": {"count": 1},
    }
    result = declarations(truth, found)
    assert result["precision"] == result["recall"] == 0.5
    assert result["mismatch"] == {"x": {"count": [8, 12]}}
    assert result["extra"] == result["missing"] == ["x"]
    assert result["unlabelled"] == ["z"]


@pytest.fixture(name="example")
def sample_case():
    """Two parallel selectors choose a packed payload."""
    names = ["lo", "hi", "left", "right", "other", "next"]
    return {
        "types": {k: {"count": 2} for k in names},
        "tables": names[2:],
        "fields": names + ["start"],
        "groups": [names[:2], names[2:]],
        "constants": ["start"],
        "records": {"row": names},
        "cursors": ["index"],
        "lane_groups": [names[2:4], names[4:]],
        "pairs": [names[:2]],
    }


def test_table_inventory_is_not_a_layout(example):
    """Seeing every field identifier cannot establish how the fields are related."""
    case = example
    result = score(
        case, {"tables": case["tables"], "types": {"start": {"kind": "constant"}}}
    )
    assert result["tables"]["recall"] == 1
    assert result["data_fields"]["missing"] == ["hi", "lo"]
    assert result["constants"]["tp"] == 1
    assert result["groups"]["tp"] == 0
    assert result["groups"]["precision"] is None
    assert result["records"]["fn"] > 0
    assert result["cursors"]["fn"] == 1
    assert result["lanes"]["fn"] == 2


def test_export(tmp_path, monkeypatch):
    """Test role inversion, alias extents, scalar and immutable declarations."""
    folder = tmp_path / "abcdef" / "before"
    folder.mkdir(parents=True)
    (folder / "lift.h").write_text(
        "#define alias_LEN 2\n#define alias_ORG 0xF0\n#define table2 ((const uint8_t *)(B0 + 1))\n",
        encoding="ascii",
    )
    (folder / "lift.c").write_text(
        "uint8_t pos;\nuint8_t lanes[3];\nstatic const uint8_t K0[] = {0,1};\n",
        encoding="ascii",
    )
    row = {
        "names": {"table2": "view", "pos": "offset", "K0": "offsets", "lanes": "state"},
        "records": {
            "column": {"fields": ["view", "offsets"], "cursors": {"offset": []}}
        },
    }
    label = {
        "family": "player",
        "constants": [],
        "pairs": [],
        "groups": [["table2", "K0"]],
        "aliases": {"table2": "alias"},
    }
    for name, data in (("review", {"abc": label}), ("results", {"player": row})):
        (tmp_path / (name + ".json")).write_text(json.dumps(data), encoding="ascii")
    monkeypatch.setattr(freeze_layout, "SNAPSHOT", tmp_path)
    monkeypatch.setattr(freeze_layout, "STUDY", tmp_path)
    freeze_layout.freeze()
    case = load(tmp_path / "expected.json")["abcdef"]
    assert case["cursors"] == {"pos": "offset"}
    assert case["types"]["table2"] == {
        "origin": 240,
        "count": 2,
        "type": "uint8_t",
        "writable": False,
    }
    assert case["types"]["lanes"]["writable"]
    assert not case["types"]["K0"]["writable"]
    with pytest.raises(ValueError, match="missing type"):
        freeze_layout.freeze_case(row, {**label, "aliases": {}}, folder)
    with pytest.raises(ValueError, match="ambiguous role"):
        freeze_layout.freeze_case({**row, "names": {"a": "x", "b": "x"}}, label, folder)
    with pytest.raises(ValueError):
        freeze_layout.freeze_case(row, {**label, "groups": [["a", "b"]]}, folder)


def test_logical_record_independence(example):
    """A split-address group and the record it points to can differ."""
    case = example
    actual = {
        "groups": [["lo", "hi"]],
        "records": {"row": ["lo", "hi", "left", "right", "next", "other"]},
    }
    report = score(case, actual)
    assert report["groups"]["tp"] == 1
    assert report["records"]["tp"] == 15
    assert report["records"]["exact"]["tp"] == 1
    assert report["data_fields"]["tp"] == 6


def test_lane_partition(example):
    """A shared field layout can be instantiated at distinct lane bases."""
    case = example
    report = score(
        case, {"groups": [["left", "right", "other"]], "lanes": [["left", "right"]]}
    )
    assert report["groups"]["tp"] == 3
    assert report["lanes"]["tp"] == 1
    assert report["lanes"]["fp"] == 0
