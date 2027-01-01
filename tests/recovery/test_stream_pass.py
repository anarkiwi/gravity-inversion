"""Regression cases for guarded traversal and source rewriting."""

from sidlifter.recovery.stream_pass import analyze

HEADER = b"#define array1 ((uint8_t *)(B + 4))\n"


def sample(body, helper=""):
    """A lane load, indexed read and writeback."""
    return analyze(
        (
            helper
            + """
void tick(uint8_t lane){
 uint8_t p = array1[lane];
 uint8_t tag = data[p];
 """
            + body
            + """
 array1[lane] = p + 1;
}
"""
        ).encode(),
        HEADER,
    )


def test_helper():
    """Composition includes the path bypassing the helper."""
    report, (source, header) = sample(
        "if(tag & 1) p=decode(tag,p);",
        """
uint8_t decode(uint8_t flags, uint8_t q){
 if(flags & 2){use(data[q]); q=q+1;}
 if(flags & 4) q=q+2;
 return q+1;
}
""",
    )
    (row,) = report["streams"]
    assert row["offsets"] == {"start": [1, 2, 3, 4, 5]}
    assert b"decode(tag,cursor)" in source and b"cursor += 2" in source
    assert b"stream_pos_1[lane] = cursor + 1" in source
    assert b"#define stream_pos_1 " in header


def test_redirect():
    """A redirect replaces the origin rather than adding to it."""
    report, (source, _) = sample("if(!tag) p=data[p+1]; if(tag>127) p=p+1;")
    assert report["streams"][0]["offsets"] == {"start": [1, 2], "data[p+1]": [1, 2]}
    assert b"++cursor" in source


def test_loop():
    """A trap terminates a path. A continue starts a new dispatch."""
    report, _ = sample("""
 for(;;){
   tag=data[p];
   if(!tag){break;}
   if(tag<5){
     ++p;
     continue;
   }
   if(tag==6){trap(1);}
   p=p+2;
 }
 """)
    (row,) = report["streams"]
    assert row["offsets"] is None and row["loop"]["writeback"] == 1
    assert [(e["edge"], e["stride"]) for e in row["loop"]["paths"]] == [
        ("break", 0),
        ("continue", 1),
        ("trap", 0),
        ("continue", 2),
    ]


def test_reject():
    """Unknown calls, address escapes and shadowing block a summary."""
    for body in (
        "p=unknown(p);",
        "p=tag;",
        "p++; take(&p);",
        "p++; {uint8_t p=0;}",
        "p+=tag;",
    ):
        report, (source, _) = sample(body)
        assert not report["streams"] and b"cursor" not in source


def test_ring():
    """An arbitrary mask need not be modular arithmetic."""
    for mask, expected in [(31, [32]), (30, [])]:
        report, _ = analyze(
            f"""void step(uint8_t i){{
 use(table[array1[i]]);
 array1[i]=(array1[i]+i)&{mask};
}}""".encode(),
            HEADER,
        )
        assert [x["modulus"] for x in report["rings"]] == expected


def test_shared():
    """Map the caller lane to actual helper parameters."""
    report, _ = analyze(
        b"""
void advance(uint8_t k){array1[k]=array1[k]+4;}
void step(uint8_t i){
 uint8_t tag = table[array1[i]];
 if(tag) advance(i);
}
""",
        HEADER,
    )
    (shared,) = report["shared"]
    assert shared["helpers"][0]["guards"] == [["(tag)"]]


def test_join():
    """Do not compose mutually exclusive advances or split a single arm."""
    report, _ = sample("if(tag) {p=p+1; p=p+2;} else {p=p+5;}")
    assert report["streams"][0]["offsets"] == {"start": [4, 6]}


def test_unresolved_loops():
    """Unsupported loop tails retain evidence without an inferred path."""
    for body in (
        "while(tag) {p++;}",
        "for(;tag;) {p++;}",
        "for(;;){\n if(tag) break;\n p++;\n}",
        "for(;;){\n if(tag){p++;}\n use(tag);\n}",
        "for(;;){\n switch(tag){default: p++;}\n}",
    ):
        report, _ = sample(body)
        (row,) = report["streams"]
        assert row["offsets"] is None and row["loop"] is None


def test_nested():
    """Preserve the old position for overflow checks in a resetting helper."""
    code = b"""
void advance(uint8_t i){
 array2[i]=0;
 uint8_t old=array1[i];
 array1[i]=old+1;
 if(old==255) trap(1);
}
void tick(uint8_t i){
 use(table[array1[i]]);
 use(table[array2[i]]);
 advance(i);
}
"""
    header = (
        b"#define array1 ((uint8_t *)(B0 + 8))\n#define array2 ((uint8_t *)(B0 + 3))\n"
    )
    report, (result, _) = analyze(code, header)
    assert report["shared"][0]["helpers"][0]["resets"][0]["cell"] == "array2[i]"
    assert b"old=stream_pos_1[i]++;" in result and b"nested_pos_2[i]=0;" in result
    assert b"++;" not in analyze(code, HEADER)[1][0]
    assert b"++;" not in analyze(code.replace(b"old+1", b"old+4"), header)[1][0]
