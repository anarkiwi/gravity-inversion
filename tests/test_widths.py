"""Typed register sinks, split source pairs and evidence in discovery reports."""

import json

import pytest
from pysidtracker import notefreq

from sidlifter import (
    discovery,
    lifttriage,
    pitchtables,
    sidwidth,
    stages,
    why,
)

PRELUDE = """#include "lift.h"
typedef unsigned char byte;
void io_write(unsigned address,byte value);
byte a[256],b[256],save[3];
"""
TAGS = ["SID_V_FREQ_LO", "SID_V_FREQ_HI"]


def snapshot(root, body, types=(), header="", helpers=()):
    """Create an AST fixture with the sidecar layout exported by the lifter."""
    (root / "lift.h").write_text(
        "#define a_ORG 16\n#define b_ORG 272\n" + header, encoding="utf-8"
    )
    path = root / "lift.c"
    path.write_text(PRELUDE + body, encoding="utf-8")
    info = {"extents": {"types": types}, "provenance": {"field_words": helpers}}
    (root / "info.json").write_text(json.dumps(info), encoding="utf-8")
    return discovery.group([path])


def test_typed_sources(tmp_path):
    """Trace register bytes through copies and calls, excluding address arithmetic."""
    rows = snapshot(
        tmp_path,
        """
static byte pick(byte x){return x;}
static void high(byte i,byte v){save[i]=v;}
void play(byte i,byte n,unsigned w) {
    byte t = a[n];
    high(i,b[n]);
    io_write(0xd400+i*7,pick(t));
    io_write(0xd401+i*7,save[i]);
    io_write(0xd403,w>>8);
    io_write(0xd415,w&7);
    io_write(0xd416,w>>3);
    io_write(0xd40a,b[n]+(i<n));
    io_write(0xd404,1);
    io_write(0xd400+i*n,n);
    io_write(0xd400,1);
    io_write(0xd401,i?i:n);
}
""",
        [{"fields": [[16, 271, TAGS], [272, 527, TAGS]], "words": [], "unequal": []}],
    )
    sites = [s for r in rows for s in r["sites"] if s["kind"] == "sid-word"]
    assert len(sites) == 8
    assert {(s["word"], s["shift"], s["part_bits"]) for s in sites} >= {
        ("pulse-width", 8, 4),
        ("frequency", 8, 8),
        ("filter-cutoff", 0, 3),
        ("filter-cutoff", 3, 8),
    }
    assert sum(s["reason"] == "word-extract" for s in sites) == 2
    assert any(s["reason"] == "high-arithmetic-with-comparison" for s in sites)
    pairs = [s for r in rows for s in r["sites"] if s["kind"] == "sid-byte-pair"]
    assert len(pairs) == 1 and pairs[0]["arrays"] == ["a", "b"]
    assert pairs[0]["reason"] == "ambiguous-low-half"
    assert sidwidth.field(0x1000) is None
    assert sidwidth.field(0xD40E)[0].bits == 16


@pytest.mark.parametrize(
    "tags,words,reason",
    [
        ([TAGS[:1], TAGS[1:]], [[16, 272]], "layout-word-emitted-as-bytes"),
        ([TAGS[:1], TAGS[1:]], [[272, 16]], "different-word-pair"),
        ([[], []], [], "no-common-half-tags"),
        ([["alo"], ["ahi"]], [], "unresolved-sink-pair"),
    ],
)
def test_pairing_reason(tmp_path, tags, words, reason):
    """The measured word's order must agree with the layout's pairing."""
    rows = snapshot(
        tmp_path,
        """
unsigned word(byte n){byte v=a[n]; return ((unsigned)b[n]<<8)|v;}
unsigned helper(byte i){return a[i]|((unsigned)b[i]<<8);}
""",
        [{"fields": [[16, 271, tags[0]], [272, 527, tags[1]]], "words": words}],
        helpers=[{"function": "helper"}],
    )
    (pair,) = [s for r in rows for s in r["sites"] if s["kind"] == "split-word"]
    assert pair["reason"] == reason and pair["function"] == "word"
    assert pair["bases"] == [16, 272]
    assert not any("addr:" in q for q in lifttriage.queries(pair))
    (tmp_path / "because.json").write_text("{}", encoding="utf-8")
    assert any("addr:0x110" in q for q in lifttriage.queries(pair))


def test_record_lanes(tmp_path):
    """Check a pitched word inside a record with additional unrelated fields."""
    data = bytes(
        v
        for i, j in zip(notefreq.PAL_FREQ_LO, notefreq.PAL_FREQ_HI)
        for v in (99, j, 74, i, 88)
    )
    (tmp_path / "facts.json").write_text(
        json.dumps({"song": {"access": [[42, 0, 24], [43, 0, 22], [44, 0, 23]]}}),
        encoding="utf-8",
    )
    rows = snapshot(
        tmp_path,
        """
const unsigned char bank[]={bank_INIT};
unsigned read(byte i){unsigned k=i*5; return bank[k+3]|((unsigned)bank[k+1]<<8);}
void direct(byte j){unsigned z=5*j; io_write(0xd400+j,bank[z+3]); io_write(0xd401+j,bank[z+1]);}
""",
        header="#define bank_ORG 16\n#define bank_INIT "
        + ",".join(map(str, data))
        + "\n",
    )
    pitched = [s for r in rows for s in r["sites"] if "pitch" in s]
    assert len(pitched) == 2
    for site in pitched:
        assert [r["readers"] for r in site["ranges"]] == [[42], [43]]
        assert all(not r["first_read"] for r in site["ranges"])
        assert sum("range:" in q for q in lifttriage.queries(site)) == 2
        low, high = lifttriage.spans(site)
        assert low[0] == 19 and high[0] == 17 and low[2] == high[2] == 5
    assert all(
        s["pitch"]["stride"] == 5 and s["pitch"]["lanes"] == [3, 1] and s["bits"] == 16
        for s in pitched
    )
    assert pitchtables.pitch_run(bytes(96), bytes(96)) is None
    assert pitchtables.pitch_run(notefreq.PAL_FREQ_HI, notefreq.PAL_FREQ_LO) is None
    assert pitchtables.pitch_run(bytes(10), bytes(10)) is None
    path = tmp_path / "report.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    out = tmp_path / "causes.json"
    assert lifttriage.main([str(path), "--json", str(out)]) == 0
    causes = json.loads(out.read_text(encoding="utf-8"))
    assert sum(c["count"] for c in causes) == sum(len(r["sites"]) for r in rows)
    assert any("line:" in q for c in causes for q in c["queries"])
    assert (
        lifttriage.main(
            [str(path), "--metric", "split-word", "--reason", "frequency/one-array"]
        )
        == 0
    )
    assert lifttriage.main([str(path), "--target", "missing"]) == 1


def test_packed_fields(tmp_path):
    """Only contributing bits of each input reach a named field."""
    rows = snapshot(
        tmp_path,
        """
void play(byte i,byte x){
    byte env = ((a[i] + 1) & 15) | (b[i] << 4);
    io_write(0xd405 + 7*i, env);
    io_write(0xd406, (a[i] & 0xf0) | 5);
    io_write(0xd404, (x & 0xfe) | 1);
    io_write(0xd417, ((x >> 4) & 15) ^ 1);
    io_write(0xd418, (x & 7) | 0x98);
}
""",
    )
    fields = {
        s["field"]: s for row in rows for s in row["sites"] if s["kind"] == "sid-field"
    }
    assert len(fields) == 14
    assert fields["attack"]["sources"] == ["b[i]"]
    assert fields["decay"]["reason"] == "arithmetic"
    assert fields["release"]["value"] == 5
    assert fields["sustain"]["sources"] == ["a[i]"]
    assert fields["gate"]["value"] == 1
    assert fields["waveform"]["sources"] == ["x"]
    assert fields["routing"]["reason"] == "mixed"
    assert fields["resonance"]["value"] == 0
    assert fields["volume"]["reason"] == "mixed"
    assert fields["filter-mode"]["value"] == 1
    assert fields["mute-voice-3"]["value"] == 1
    assert lifttriage.reason(fields["attack"]) == "attack/table-read"
    assert "b[i]" in lifttriage.diagnosis(fields["attack"])


def test_boolean_field(tmp_path):
    """Conversion to a flag cannot propagate the upper input bits."""
    rows = snapshot(tmp_path, "void f(byte i){io_write(0xd404, (_Bool)(i | 128));}")
    sites = [s for r in rows for s in r["sites"] if s["kind"] == "sid-field"]
    assert all(s["value"] == 0 for s in sites if s["field"] != "gate")
    assert next(s for s in sites if s["field"] == "gate")["reason"] == "expression"


def test_init_expansion(tmp_path):
    """One physical source line may expand to multiple distinct register writes."""
    rows = snapshot(
        tmp_path,
        "void cgen_init(void){RESET;}",
        header="#define RESET io_write(0xd404,1); io_write(0xd404,0); io_write(0xd400,3)\n",
    )
    parts = {r["reason"]: r for r in lifttriage.explain(rows)}
    assert parts["init/gate/constant"]["distinct_writes"] == 2
    assert parts["init/frequency/low/constant"]["example"]["write"] == 3


def test_lane_evidence(tmp_path):
    """Match pitch offsets against access facts independently of the declared base."""
    facts = tmp_path / "facts.json"
    facts.write_text(
        json.dumps(
            {
                "song": {"access": [[10, 0, 19], [20, 0, 21], [30, 1, 19]]},
                "synthetic": {"access": [[40, 0, 24]]},
            }
        ),
        "utf-8",
    )
    read = lifttriage.range_reader(facts)
    got = read(19, 28, 5)
    assert got["first_read"] and got["bytes_read"] == 2
    assert got["readers"] == [10, 40] and got["writers"] == [30]
    assert got["origin"] == "song"
    assert not read(16, 19, 1)["first_read"]


def test_same_line_loads(tmp_path):
    """A second load on a shared line must not contaminate the first load's PCs."""
    body = "unsigned word(byte i){return a[i] | ((unsigned)b[i]<<8);}"
    line = PRELUDE.count("\n") + 1
    records = [
        {
            "construct": "table-read",
            "c": name,
            "lines": [line],
            "column": body.index(name + "[") + 1,
            "pcs": [pc],
            "rule": "indexed",
            "from": "instruction",
            "facts": [],
        }
        for name, pc in [("a", 42), ("b", 77)]
    ]
    (tmp_path / "info.prov.json").write_text(
        json.dumps({"constructs": records}), encoding="utf-8"
    )
    rows = snapshot(tmp_path, body)
    (pair,) = [s for r in rows for s in r["sites"] if s["kind"] == "split-word"]
    assert pair["load_pcs"] == [[42], [77]]
    assert sum("load:" in q for q in lifttriage.queries(pair)) == 2
    snap = why.Why(stages.Snapshot(tmp_path))
    assert snap.answer(f'load:{line}:{records[0]["column"]}')["chain"][0]["pcs"] == [42]
    with pytest.raises(stages.Bad):
        snap.answer("load:0:1")
    with pytest.raises(stages.Bad):
        snap.answer("load:1:2")
