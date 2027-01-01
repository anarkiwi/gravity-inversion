"""Structural checks on invented C and differential checks against frozen labels."""

from hashlib import sha256
import json
import pytest
from sidlifter.recovery import layout_eval
from sidlifter.recovery.derive_layout import derive, run

BASIC = """
uint8_t index_cell;
uint8_t amount;
uint8_t scratch;
static const uint8_t first[256]={0};
static const uint8_t second[256]={0};
static uint8_t take(uint8_t at) {
    scratch=second[at];
    if (first[at]) return at+2;
    return at+1;
}
"""


def test_reader():
    """Verify conditional increments, non-cursor selectors and dynamic steps."""
    result = derive(
        BASIC + """
    void consume(void){
        uint8_t before=index_cell;
        index_cell=take(before);
        amount=first[amount];
    }""",
        "",
    )
    assert set(result["cursors"]) == {"index_cell", "amount"}
    assert result["groups"] == [["first", "second"]]
    assert result["types"]["first"]["count"] == 256
    assert result["cursors"]["index_cell"]["targets"] == ["first", "second"]


@pytest.mark.parametrize(
    "store",
    ["index_cell=amount;", "index_cell=index_cell+0;", "amount++;", "index_cell=0;"],
)
def test_not_recurrent(store):
    """Reading and writing the same selector alone cannot establish advancement."""
    source = BASIC + "void run(void){ scratch=first[index_cell];" + store + "}"
    assert not derive(source, "")["cursors"]


def test_advance_and_copy():
    """A saved restart position requires both copy directions."""
    src = BASIC + """
    void run(void){
        uint8_t j=first[index_cell];
        if(j) amount=index_cell;
        if(j==7) index_cell=amount;
        else index_cell+=3;
    }"""
    assert derive(src, "")["cursors"]["amount"]["restores"] == "index_cell"
    assert (
        "amount"
        not in derive(src.replace("index_cell=amount;", "index_cell=2;"), "")["cursors"]
    )


def test_definite_write():
    """A helper's output cannot persist through unconditional overwrites."""
    src = BASIC + """
    static void reset(void){ index_cell=1; }
    void run(void){ reset(); scratch=first[index_cell++]; }
    """
    assert not derive(src, "")["cursors"]
    assert (
        "index_cell"
        in derive(src.replace("reset();", "if(amount)reset();"), "")["cursors"]
    )


def test_ordered_pointer():
    """Swapping the high byte must reverse the inferred pointer type."""
    src = BASIC + """
    uint8_t low,high;
    uint8_t get(void){return first[(high<<8)|low];}
    """
    assert derive(src, "")["pairs"] == [("low", "high")]
    assert derive(src.replace("(high<<8)|low", "(low<<8)|high"), "")["pairs"] == [
        ("high", "low")
    ]
    assert not derive(src.replace("<<8", "<<3"), "")["pairs"]


def test_slice():
    """Separate overlapping read and write views while preserving address equality."""
    header = "#define a_ORG 0x2100\n#define b_ORG 0x2108\n#define at 12\n"
    src = BASIC + """
    uint8_t a[64],b[32];
    void run(uint8_t ch){
       uint8_t k=a[at+ch];
       scratch=first[k];
       b[0x210c + ch - b_ORG]=k+1;
    }"""
    assert set(derive(src, header)["cursors"]) == {"b[0x210C + lane - b_ORG]"}
    assert not derive(src, header.replace("at 12", "at 13"))["cursors"]


def test_batch(tmp_path):
    """Keep wholly unrelated cases in the denominator."""
    folder = tmp_path / "input"
    folder.mkdir()
    (folder / "lift.c").write_text("void foo(void){}", encoding="ascii")
    (folder / "lift.h").write_bytes(b"")
    run(tmp_path, tmp_path / "out")
    assert not json.loads((tmp_path / "out/input.json").read_bytes())["tables"]


def test_partial_labels(tmp_path, monkeypatch):
    """Missing and additional predictions have different meanings with partial labels."""
    monkeypatch.setattr(layout_eval, "ARCHIVE", tmp_path)
    monkeypatch.setattr(layout_eval, "STUDY", tmp_path)
    labels = {"unit": {"family": "synthetic", "cursors": ["amount", "missing"]}}
    (tmp_path / "archive-labels.json").write_text(json.dumps(labels), encoding="ascii")
    folder = tmp_path / "unit"
    folder.mkdir()
    (folder / "lift.c").write_text(
        BASIC + "void run(void){scratch=first[index_cell++]+second[amount++];}",
        encoding="ascii",
    )
    (folder / "lift.h").write_bytes(b"")
    actual = layout_eval.archive()["unit"]
    assert actual["matched"] == ["amount"]
    assert actual["other"] == ["index_cell"]
    assert actual["missing"] == ["missing"]


def test_relabel(tmp_path):
    """Compare independent names for the same advancing index and reject stale labels."""
    body = (
        BASIC.replace("first", "table1")
        + "void run(void){scratch=table1[index_cell++];}"
    )
    data = {"lift.c": body, "lift.h": ""}
    for folder, name in (("input", "index_cell"), ("raw", "array5")):
        path = tmp_path / folder / "case"
        path.mkdir(parents=True)
        for key, value in data.items():
            (path / key).write_text(value.replace("index_cell", name), encoding="ascii")
    labels = {
        "cursors": ["index_cell"],
        "types": {"index_cell": {"count": 1}},
        "tables": ["table1"],
        "groups": [],
        "constants": [],
        "fields": [],
        "pairs": [],
        "records": {},
        "aliases": {"index_cell": "array5"},
        "sha256": {k: sha256(v.encode()).hexdigest() for k, v in data.items()},
    }
    (tmp_path / "expected.json").write_text(
        json.dumps({"case": labels}), encoding="ascii"
    )
    paths = (tmp_path / "input", tmp_path / "raw", tmp_path)
    modes = layout_eval.evaluate(*paths)["case"]
    assert all(v["cursors"]["tp"] == 1 for v in modes.values())
    (tmp_path / "input/case/lift.h").write_bytes(b"changed")
    with pytest.raises(ValueError, match="lift.h"):
        layout_eval.evaluate(*paths)
