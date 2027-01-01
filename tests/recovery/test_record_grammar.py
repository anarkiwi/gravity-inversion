"""Canonical shapes and consumption sites for synthetic generated records."""

import json
from sidlifter.recovery.record_grammar import report, describe
from sidlifter.recovery.traversal import parse

CODE = b"""
static uint8_t decode_x(uint8_t cursor) {
 uint8_t tag = data[cursor];
 if(tag == 5) cursor=rdC0(tag, cursor + 1);
 else cursor=other(tag,cursor);
 sink(tag);
 return cursor + 1;
}
"""


def shape(code):
    """Shape of one complete consumer."""
    (fn,) = parse(code)[1].values()
    return describe(fn)["shape"]


def test_identity():
    """Binding names vary, branch constants and external effects do not."""
    original = shape(CODE)
    assert (
        shape(CODE.replace(b"tag", b"event").replace(b"data", b"array42")) == original
    )
    assert shape(CODE.replace(b"== 5", b"== 7")) != original
    assert shape(CODE.replace(b"sink", b"other_sink")) != original
    assert shape(CODE.replace(b"+ 1", b"- 1")) != original


def test_branches():
    """The same load position can redirect or delegate on opposite arms."""
    sites = describe(parse(CODE)[1]["decode_x"])["sites"]
    assert [
        (s["kind"], s["guards"])
        for s in sites
        if s["kind"] in ("redirect", "returned_position")
    ] == [("redirect", ["(tag == 5)"]), ("returned_position", ["!(tag == 5)"])]
    assert sum(s["kind"] == "field" for s in sites) == 2


def test_inventory(tmp_path):
    """Compare across cases, including a loop with an explicit writeback."""
    (tmp_path / "results.json").write_text(json.dumps({"A": {}, "B": {}}))
    for name in ("A", "B"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "lift.c").write_bytes(CODE)
    with (tmp_path / "A" / "lift.c").open("ab") as stream:
        stream.write(b"""
static void consume_commands(void){
 uint8_t cursor=stream_pos_1[0];
 stream_pos_2[0]=0;
 for(;;){
  ++cursor;
  if(data[cursor]) break;
  cursor += 2;
  dummy=3;
  continue;
 }
 stream_pos_1[0]=cursor;
}
void ignored(void){}
""")
    out = report(tmp_path)
    assert sorted(map(len, out["shapes"].values())) == [1, 2]
    assert [s["kind"] for s in out["decoders"]["A/consume_commands"]["sites"]] == [
        "load",
        "set_position",
        "step",
        "field",
        "break",
        "step",
        "continue",
        "writeback",
    ]
