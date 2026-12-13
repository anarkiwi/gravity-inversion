"""deity-informant's table extents against each curated tune's ground-truth tables
(``tunes/<tune>/tables.json``, ``tools/tabletruth.py``): every table play's indexed accesses reach
spans exactly one object, and every overrun is a read past its true table to its last entry.
"""

import functools
import json
from types import SimpleNamespace

import pytest

import tablesources
import tabletruth
from constructs import ROOT, load

TUNES = tuple(
    t
    for t in ("commando", "automatas", "incoherent", "emomyst", "ghouls")
    if tabletruth.truth_path(t).exists()
)

#: Tables whose extents differ from the truth today: ``(tune, start): verdict``.
KNOWN = {
    ("commando", 0x1476): "short",
    ("commando", 0x1479): "short",
    ("commando", 0x14A6): "late",
    ("commando", 0x14C6): "late",
    ("incoherent", 0x0CCF): "late",
    ("incoherent", 0x0D2F): "late",
    ("emomyst", 0x1063): "short",
    ("emomyst", 0x11AB): "short",
    ("emomyst", 0x1840): "short",
    ("emomyst", 0x1850): "split",
    ("emomyst", 0x18D1): "split",
    ("emomyst", 0x1931): "split",
    ("emomyst", 0x19F2): "early",
    ("emomyst", 0x1A70): "early",
    ("emomyst", 0x1C40): "late",
    ("emomyst", 0x1C4E): "late",
    ("emomyst", 0x1C5C): "late",
    ("emomyst", 0x2437): "short",
    ("emomyst", 0x244E): "short",
    ("emomyst", 0x2463): "short",
    ("ghouls", 0x6B1F): "short",
    ("ghouls", 0x6B22): "short",
    ("ghouls", 0x6B25): "short",
    ("ghouls", 0x6B28): "short",
    ("ghouls", 0x6B2B): "short",
    ("ghouls", 0x6B2E): "short",
    ("ghouls", 0x6CB7): "short",
    ("ghouls", 0x6CCC): "short",
    ("ghouls", 0x6CE1): "short",
    ("ghouls", 0x6CF6): "short",
    ("ghouls", 0x6D0B): "short",
    ("ghouls", 0x6D20): "short",
    ("ghouls", 0x6D35): "late",
    ("ghouls", 0x6D96): "split",
}

#: Overrun checks that fail today: ``(tune, kind)`` of ``tabletruth.overruns``.
KNOWN_OVERRUNS = {
    ("emomyst", "false"),
    ("emomyst", "wrong"),
    ("ghouls", "missed"),
    ("ghouls", "wrong"),
}


def _truth(tune):
    return json.loads(tabletruth.truth_path(tune).read_text(encoding="utf-8"))


@functools.cache
def _layout(tune):
    return tabletruth.tune_layout(tune)


def _tables():
    """``(tune, start)`` of every indexable truth table: more than one entry, not a stream a
    pointer targets."""
    out = []
    for tune in TUNES:
        for s, _, r in tabletruth.spans(_truth(tune)):
            if r["count"] > 1 and "target_of" not in r and r["kind"] != "stream":
                mark = (
                    [pytest.mark.xfail(strict=True, reason=KNOWN[(tune, s)])]
                    if (tune, s) in KNOWN
                    else []
                )
                out.append(pytest.param(tune, s, id=f"{tune}-{s:04X}", marks=mark))
    return out


@pytest.mark.parametrize("tune", TUNES)
def test_truth_is_the_image(tune):
    """The truth's bytes are the PSID's, its tables inside the image and disjoint."""
    truth = _truth(tune)
    assert truth["mismatches"] == []
    spans = tabletruth.spans(truth)
    lo, hi = truth["load"], truth["load"] + truth["size"]
    assert all(lo <= s < e <= hi for s, e, _ in spans)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


@pytest.mark.parametrize("tune", [t for t in TUNES if t in tabletruth.SOURCES])
def test_truth_rebuilds(tune):
    """The committed truth is what its source gives."""
    assert tabletruth.build(tune) == _truth(tune)


@pytest.mark.slow
@pytest.mark.parametrize("tune,start", _tables())
def test_table_extent(tune, start):
    """A table play's indexed accesses reach is one object spanning exactly it."""
    v = tabletruth.verdicts(_truth(tune), _layout(tune))
    assert v.get(start, "exact") == "exact"


@pytest.mark.slow
@pytest.mark.parametrize("kind", ["false", "missed", "wrong"])
@pytest.mark.parametrize("tune", TUNES)
def test_overruns(tune, kind, request):
    """No overrun inside its true table, no unreported read past one, and every overrun's last
    valid entry the same field of the true table's last record."""
    if (tune, kind) in KNOWN_OVERRUNS:
        request.applymarker(pytest.mark.xfail(strict=True))
    from deity_informant.extents import label  # pylint: disable=import-outside-toplevel

    got = dict(
        zip(
            ("false", "missed", "wrong"),
            tabletruth.overruns(_truth(tune), _layout(tune), label),
        )
    )
    assert got[kind] == []


def test_verdicts_name_how_objects_differ():
    """Each way an object can differ from its table is named."""
    table = (0x10, 0x20)
    cases = {
        "missing": [],
        "split": [(0x10, 0x18), (0x18, 0x20)],
        "exact": [(0x10, 0x20)],
        "merged": [(0x08, 0x28)],
        "early": [(0x08, 0x20)],
        "late": [(0x12, 0x20)],
        "short": [(0x10, 0x1E)],
        "long": [(0x10, 0x22)],
    }
    for want, objs in cases.items():
        assert (
            tabletruth.verdict(*table, objs) == want
        )  # pylint: disable=protected-access


def test_last_valid_is_the_same_field_of_the_last_record():
    """Past a table of 8-byte records, a field's read takes that field of the last record."""
    home = (0x1000, 0x1068, {"kind": "records", "stride": 8})
    assert tabletruth.last_valid(home, 0x1003) == 0x1063
    assert tabletruth.last_valid((0x2000, 0x20C0, {"kind": "words"}), 0x2001) == 0x20BF


def test_root_holds_the_tunes():
    """The truth files live beside their tunes."""
    assert tabletruth.truth_path("commando").parent == ROOT / "tunes" / "commando"


def _layout_of(sites, objects=()):
    """A layout of ``{(pc, store): (base, [indices])}`` sites and ``(start, end, overruns)``
    objects, each overrun ``(pc, store, past, last)``."""
    return SimpleNamespace(
        site={k: {"base": b, "ix": ix} for k, (b, ix) in sites.items()},
        objects=[
            {
                "start": s,
                "end": e,
                "overruns": [
                    SimpleNamespace(pc=pc, store=st, past=set(p), last=lv)
                    for pc, st, p, lv in ovr
                ],
            }
            for s, e, ovr in objects
        ],
    )


TABLES = {
    "regions": [
        {"kind": "bytes", "labels": ["a"], "addr": 0x10, "size": 4, "count": 4},
        {
            "kind": "bytes",
            "labels": ["b"],
            "addr": 0x14,
            "size": 12,
            "count": 12,
            "views": [
                {"labels": ["wide"], "addr": 0x16, "size": 10, "count": 10},
                {"labels": ["narrow"], "addr": 0x18, "size": 4, "count": 4},
            ],
        },
    ],
    "blocks": [{"labels": ["clear"], "addr": 0x10, "size": 16}],
}


def test_home_is_the_table_a_site_reads():
    """A site based below a table (``lda t-1,y``) indexes the table its accesses fall in, and
    a site based in a view indexes the narrowest view holding its base."""
    assert tabletruth.home_at(TABLES, 0x13, [0x14, 0x15])[:2] == (0x14, 0x20)
    assert tabletruth.home_at(TABLES, 0x19, [0x19, 0x1C])[:2] == (0x18, 0x1C)
    assert tabletruth.home_at(TABLES, 0x15, [0x15])[:2] == (0x14, 0x20)
    assert tabletruth.home_at(TABLES, 0x40, []) is None


def test_overruns_name_false_missed_and_wrong():
    """A reported overrun inside the site's table is false, a read past it unreported is
    missed, a reported read past it with another last entry is wrong, and a site inside a
    block is none of them."""
    truth = {k: v for k, v in TABLES.items() if k != "blocks"}
    lay = _layout_of(
        {(1, False): (0x18, [0, 4, 5]), (2, False): (0x10, [0, 1])},
        [
            (0x18, 0x1C, [(1, False, [0x1C], 0x1B)]),
            (0x10, 0x12, [(2, False, [0x11], 0x10)]),
        ],
    )
    false, missed, wrong = tabletruth.overruns(truth, lay, lambda pc, st: f"R{pc}")
    assert false == [["R2", 0x10, [0x11]]]
    assert missed == [["R1", 0x18, [0x1D]]]
    assert not wrong
    lay.objects[0]["overruns"][0].past = {0x1C, 0x1D}
    lay.objects[0]["overruns"][0].last = 0x1A
    assert tabletruth.overruns(truth, lay, lambda pc, st: f"R{pc}")[2] == [
        ["R1", 0x18, [0x1A, 0x1B]]
    ]
    assert tabletruth.overruns(TABLES, lay, lambda pc, st: f"R{pc}") == ([], [], [])


def test_verdicts_count_only_the_table_a_site_indexes():
    """A read past a table does not make the next table one play indexes."""
    lay = _layout_of({(1, False): (0x10, [0, 1, 2, 3, 4, 5])}, [(0x10, 0x14, [])])
    assert tabletruth.verdicts(TABLES, lay) == {0x10: "exact"}


def test_records_end_at_their_last_field():
    """Three interleaved records of 7 bytes whose fields sit at 0 and 2 span 17 bytes."""
    r = tablesources.records("v", {"x": 0x100, "y": 0x102}, 7, 3)
    assert (r["addr"], r["size"], r["count"], r["stride"]) == (0x100, 17, 3, 7)
    assert [f["offset"] for f in r["fields"]] == [0, 2]
    home = (0x100, 0x111, r)
    assert tabletruth.last_valid(home, 0x102) == 0x110


def test_rising_and_equal_tempered():
    """The rising run of a frequency table ends where its words fall; C0 and A4 on the NTSC
    clock are 268 and 7217, and C8 clamps to $FFFF."""
    lo, hi = bytes([1, 2, 3, 0]), bytes([0, 0, 0, 0])
    assert tablesources.rising(lo, hi) == 3
    assert [tablesources.equal_tempered(n) for n in (0, 57, 96)] == [268, 7217, 0xFFFF]


def _ghouls_psid():
    path = ROOT / load("ghouls")["psid"]
    if not path.exists():
        pytest.skip("no ghouls fixture")
    return bytearray(path.read_bytes())


def test_follin_checks_refute_a_changed_image():
    """The ghouls declaration's checks fail where the image no longer bears it out: a note
    off the equal-tempered scale, a command handler on a BRK, an effect list naming no voice
    and a dispatch through other tables."""
    psid = _ghouls_psid()
    base, off, _ = tablesources.sid_body(bytes(psid))
    lo, hi = tablesources.FOLLIN_JUMPS[0][1:]
    notes, fx = tablesources.FOLLIN_NOTES[0], tablesources.FOLLIN_FX
    first = psid[off + fx[0] - base] | psid[off + fx[1] - base] << 8
    for addr, value in (
        (notes + 40, psid[off + notes + 40 - base] ^ 0x10),
        (lo + 3, 0x24),
        (hi + 3, 0x6B),
        (first, 1),
    ):
        psid[off + addr - base] = value
    at = bytes(psid).find(bytes([0xBD, 0x37, 0x6C]))
    psid[at + 1] = 0x38
    bad = set(tablesources.follin(bytes(psid))["mismatches"])
    assert {notes + 40, lo + 3, first, lo} <= bad


def test_finish_compares_all_but_state():
    """A byte the library holds otherwise than the image is a mismatch unless it is a
    variable's, and explicit groups replace the adjacency guess."""
    psid = bytes(_ghouls_psid())
    base, _, body = tablesources.sid_body(psid)
    mem = bytearray(bytes(base) + body + bytes(0x10000 - base - len(body)))
    mem[0x6B1F] ^= 1
    mem[0x6D35] ^= 1
    regs = [
        tablesources.region("s", 0x6B1F, 3, role="state"),
        tablesources.region("t", 0x6B22, 3),
        tablesources.region("u", 0x6D35, 3),
    ]
    rec = tablesources.finish("x", psid, regs, bytes(mem))
    assert rec["mismatches"] == [0x6D35]
    assert [r["addrs"] for r in rec["regions"] if r["kind"] == "parallel"] == [
        [0x6B1F, 0x6B22]
    ]
    rec = tablesources.grouped(rec, [["t", "u"], ["s", "x"]])
    assert [r["addrs"] for r in rec["regions"] if r["kind"] == "parallel"] == [
        [0x6B22, 0x6D35]
    ]


def test_main_builds_into_a_directory(tmp_path):
    """``build --out`` writes the truth the committed one is."""
    _ghouls_psid()
    assert tabletruth.main(["build", "ghouls", "--out", str(tmp_path)]) == 0
    got = json.loads((tmp_path / "ghouls.json").read_text(encoding="utf-8"))
    assert got == _truth("ghouls")


def test_score_prints_verdicts_and_overruns(monkeypatch, capsys):
    """``score`` names each table's verdict and each overrun disagreement."""
    lay = _layout_of(
        {(0x6398, False): (0x6D35, [1, 2, 0x6C])},
        [(0x6D36, 0x6D97, [(0x6398, False, [0x6DA1], 0x6D96)])],
    )
    monkeypatch.setattr(tabletruth, "tune_layout", lambda tune: lay)
    tabletruth.score("ghouls")
    out = capsys.readouterr().out.splitlines()
    assert "ghouls $6D35 bytes NOTES_LO: late" in out
    assert "ghouls R$6398 base $6D35: last valid $6D96, true $6D95" in out
