"""Strided access discovery over generated C and macro views."""

from sidlifter import (
    cflow,
    costs,
    geometry,
)


def test_views(tmp_path):
    """Separate index identities and preserve other, unstrided uses."""
    source = """unsigned char data[512];
#define masks ((unsigned char *)(data+17))
unsigned char freq[256], other[256];
int read(unsigned char i, unsigned char j) {
    unsigned char x = 7 * i;
    unsigned char y = x + 1;
    return masks[x] + masks[y] + freq[x] + other[i*j] + data[3]
        + other[i+j] + data[i<<2] + data[(i+i)*2-1] + masks[j*7];
}
int note(unsigned char n) {return freq[n];}
"""
    path = tmp_path / "view.c"
    path.write_text(source, encoding="utf-8")
    tree = costs.ast(path, [])
    unit = cflow.Unit(source, tree, {})
    defs = {
        n["id"]: n["inner"][0]
        for n, _ in costs.walk(unit.body("read"))
        if n.get("kind") == "VarDecl"
    }
    results = list(geometry.findings(unit, defs))
    assert [(s["base"], s["stride"], s["offsets"], s["mixed"]) for s in results] == [
        ("masks", 7, [0, 1], False),
        ("freq", 7, [0], True),
        ("data", 4, [-1, 0], False),
        ("masks", 7, [0], False),
    ]
    assert results[0]["line"] == 7
