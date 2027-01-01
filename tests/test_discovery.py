"""Discovery from generated C, snapshot evidence and cross-version reports."""

import json

from sidlifter import discovery

SOURCE = """typedef unsigned char byte;
void use(byte);
byte m[256];
byte play(byte a, byte b, byte c) {
    byte lo = a + b;
    byte sum = lo + (c < 4);
    byte flag = lo < a || sum < lo;
    byte x = a * 7;
    do { use(m[x] | m[x+1]); } while (c--);
    if (flag) return sum;
    return a > 252 || (byte)(a+3+(b<4)) < (byte)(a+3);
}
"""


def test_discover(tmp_path):
    """One site per compound test, two field offsets, original PCs on snapshot lines."""
    src = tmp_path / "lift.c"
    src.write_text(SOURCE, encoding="utf-8")
    (tmp_path / "lift.h").write_text("", encoding="utf-8")
    (tmp_path / "info.json").write_text("{}", encoding="utf-8")
    (tmp_path / "info.prov.json").write_text(
        json.dumps({"constructs": [{"lines": [7], "pcs": [10, 20]}]}), encoding="utf-8"
    )
    before = tmp_path / "old.json"
    assert discovery.main([str(tmp_path), "--json", str(before)]) == 0
    rows = json.loads(before.read_text(encoding="utf-8"))
    matches = [r for r in rows if r["kind"] == "compound-carry-candidate"]
    assert sorted(s["line"] for r in matches for s in r["sites"]) == [7, 11]
    assert [s["pcs"] for r in matches for s in r["sites"] if s["line"] == 7] == [
        [10, 20]
    ]
    assert [r["sites"][0]["offsets"] for r in rows if r["kind"] == "stride"] == [[0, 1]]
    src.write_text(SOURCE.replace("lo", "part"), encoding="utf-8")
    assert not discovery.compare(rows, discovery.group([src]))
    key = next(r["id"] for r in matches if r["sites"][0]["line"] == 11)
    assert discovery.main([str(src), "--expect", key]) == 0
    src.write_text(
        SOURCE.replace("a > 252 || (byte)(a+3+(b<4)) < (byte)(a+3)", "a+3+(b<4)>255"),
        encoding="utf-8",
    )
    assert discovery.main([str(src), "--expect", key]) == 1
    assert (
        discovery.main(
            [str(src), "--against", str(before), "--json", str(tmp_path / "new.json")]
        )
        == 0
    )
    delta = json.loads((tmp_path / "new.delta.json").read_text(encoding="utf-8"))
    assert [(r["before"], r["after"]) for r in delta if r["id"] == key] == [(1, 0)]


def test_dependencies(tmp_path):
    """A reassignment in one branch is local to that branch. Escaping values stay opaque."""
    path = tmp_path / "sample.c"
    path.write_text(
        """typedef unsigned char byte;
void escape(byte *);
int f(byte a, byte b, byte c){
    byte t=a+b;
    byte escaped=a|b;
    escape(&escaped);
    byte u,flag;
    if(c){
        u=t+c;
        flag=t<a||u<t;
    } else {
        u=b-c;
        flag=(u<t || a>b);
    }
    return flag || (escaped < t && a+b<c);
}
""",
        encoding="utf-8",
    )
    rows = list(discovery.scan(path))
    assert [r["line"] for r in rows if r["kind"] == "compound-carry-candidate"] == [10]
    assert all("escaped" not in r.get("temporaries", ()) for r in rows)
    assert any("t" in r.get("temporaries", ()) for r in rows)
