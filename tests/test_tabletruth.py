"""deity-informant's table extents against each curated tune's ground-truth tables
(``tunes/<tune>/tables.json``, ``sidlifter/tabletruth.py``): every table play's indexed accesses
reach spans exactly one object, and every overrun is a read past its true table whose reported reach
covers it and whose overrun entries' kinds the truth bears out.
"""

import functools
import json
from types import SimpleNamespace

import pytest
from deity_informant_memory.extents import label
from deity_informant.memory_adapter import extents

from sidlifter import (
    tablesources,
    tabletruth,
)
from sidlifter.constructs import ROOT, load

TUNES = tuple(
    t
    for t in ("commando", "automatas", "incoherent", "emomyst", "ghouls")
    if tabletruth.truth_path(t).exists()
)

#: Tables whose extents differ from the truth today: ``(tune, start): verdict``. Each is
#: data-bounded: its true end is where the song's data stops, which no code evidence reaches,
#: and the song set's runs read short of it (a voice's stack only two deep).
KNOWN = {
    ("ghouls", 0x6B1F): "short",
    ("ghouls", 0x6B22): "short",
    ("ghouls", 0x6B25): "short",
    ("ghouls", 0x6B28): "short",
    ("ghouls", 0x6B2B): "short",
    ("ghouls", 0x6B2E): "short",
    ("incoherent", 0x0CCF): "short",
    ("incoherent", 0x0D2F): "short",
    ("emomyst", 0x11AB): "short",
    ("emomyst", 0x2437): "short",
    ("emomyst", 0x244E): "short",
    ("emomyst", 0x2463): "short",
}

#: Overrun checks that fail today: ``(tune, kind)`` of ``tabletruth.overruns``.
KNOWN_OVERRUNS = set()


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
                mark.append(pytest.mark.xdist_group(f"layout-{tune}"))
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
@pytest.mark.local_library
def test_truth_rebuilds(tune):
    """The committed truth is what its source gives."""
    assert tabletruth.build(tune) == _truth(tune)


@pytest.mark.slow
@pytest.mark.parametrize("tune,start", _tables())
@pytest.mark.local_library
def test_table_extent(tune, start):
    """A table play's indexed accesses reach is one object spanning exactly it."""
    v = tabletruth.verdicts(_truth(tune), _layout(tune))
    assert v.get(start, "exact") == "exact"


@pytest.mark.slow
@pytest.mark.parametrize("kind", ["false", "missed", "wrong"])
@pytest.mark.parametrize(
    "tune",
    [pytest.param(t, marks=pytest.mark.xdist_group(f"layout-{t}")) for t in TUNES],
)
@pytest.mark.local_library
def test_overruns(tune, kind, request):
    """No overrun inside its true table, no unreported read past one, and every overrun's
    reach covering the bytes it reads, their kinds the truth's."""
    if (tune, kind) in KNOWN_OVERRUNS:
        request.applymarker(pytest.mark.xfail(strict=True))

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


def test_true_kinds_are_tables():
    """A byte of a table is a table's, outside them none."""
    got = [tabletruth.true_kind(TABLES, a) for a in (0x10, 0x1F, 0x20, 0x0F)]
    assert got == ["table", "table", None, None]


def test_root_holds_the_tunes():
    """The truth files live beside their tunes."""
    assert tabletruth.truth_path("commando").parent == ROOT / "tunes" / "commando"


def _layout_of(sites, objects=()):
    """A layout of ``{(pc, store): (base, [indices])}`` sites and ``(start, end, overruns)``
    objects, each overrun ``(pc, store, past, reach)`` (exclusive), its object's entries
    the bytes past its end to the reach, data."""
    return SimpleNamespace(
        site={k: {"base": b, "ix": ix} for k, (b, ix) in sites.items()},
        objects=[
            {
                "start": s,
                "end": e,
                "overruns": [
                    SimpleNamespace(pc=pc, store=st, past=set(p), reach=r)
                    for pc, st, p, r in ovr
                ],
                "entries": [[e, max(r for *_, r in ovr) - 1, "data"]] if ovr else [],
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
    missed, a reported read past it whose reach falls short of a byte it reads, or whose
    entry there the truth's kind contradicts, is wrong, and a site inside a block is none of
    them."""
    truth = {k: v for k, v in TABLES.items() if k != "blocks"}
    lay = _layout_of(
        {(1, False): (0x18, [0, 4, 5]), (2, False): (0x10, [0, 1])},
        [
            (0x18, 0x1C, [(1, False, [0x1C], 0x1E)]),
            (0x10, 0x12, [(2, False, [0x11], 0x12)]),
        ],
    )

    def name(pc, _store):
        return f"R{pc}"

    false, missed, wrong = tabletruth.overruns(truth, lay, name)
    assert false == [["R2", 0x10, [0x11]]]
    assert missed == [["R1", 0x18, [0x1D]]]
    assert not wrong
    over = lay.objects[0]["overruns"][0]
    over.past, over.reach = {0x1C, 0x1D}, 0x1D
    assert tabletruth.overruns(truth, lay, name)[2] == [
        ["R1", 0x18, ["reach", 0x1C, 0x1D]]
    ]
    over.reach = 0x1E
    lay.objects[0]["entries"] = [[0x1C, 0x1C, "data"], [0x1D, 0x1D, "code"]]
    assert tabletruth.overruns(truth, lay, name)[2] == [
        ["R1", 0x18, ["kind", 0x1D, "code", "table"]]
    ]
    assert tabletruth.overruns(TABLES, lay, name) == ([], [], [])


def test_verdicts_count_only_the_table_a_site_indexes():
    """A read past a table does not make the next table one play indexes."""
    lay = _layout_of({(1, False): (0x10, [0, 1, 2, 3, 4, 5])}, [(0x10, 0x14, [])])
    assert tabletruth.verdicts(TABLES, lay) == {0x10: "exact"}


def test_records_end_at_their_last_field():
    """Three interleaved records of 7 bytes whose fields sit at 0 and 2 span 17 bytes."""
    r = tablesources.records("v", {"x": 0x100, "y": 0x102}, 7, 3)
    assert (r["addr"], r["size"], r["count"], r["stride"]) == (0x100, 17, 3, 7)
    assert [f["offset"] for f in r["fields"]] == [0, 2]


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


@pytest.mark.local_library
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


@pytest.mark.local_library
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


def _main_ghouls(cmd, out):
    """What ``tabletruth`` command `cmd` of ghouls writes into directory `out`."""
    assert tabletruth.main([cmd, "ghouls", "--out", str(out)]) == 0
    return json.loads((out / "ghouls.json").read_text(encoding="utf-8"))


@pytest.mark.local_library
def test_main_builds_into_a_directory(tmp_path):
    """``build --out`` writes the truth the committed one is."""
    _ghouls_psid()
    assert _main_ghouls("build", tmp_path) == _truth("ghouls")


def test_score_prints_verdicts_and_overruns(monkeypatch, capsys):
    """``score`` names each table's verdict and each overrun disagreement."""
    lay = _layout_of(
        {(0x6398, False): (0x6D35, [1, 2, 0x6C])},
        [(0x6D36, 0x6D97, [(0x6398, False, [0x6DA1], 0x6DA1)])],
    )
    monkeypatch.setattr(tabletruth, "tune_layout", lambda tune: lay)
    tabletruth.score("ghouls")
    out = capsys.readouterr().out.splitlines()
    assert "ghouls $6D35 bytes NOTES_LO: late" in out
    assert "ghouls R$6398 base $6D35: reach $6DA0, true $6DA1" in out
    lay.objects[0]["overruns"][0].reach = 0x6DA2
    lay.objects[0]["entries"] = [[0x6D97, 0x6DA1, "code"]]
    tabletruth.score("ghouls")
    assert "ghouls R$6398 base $6D35: $6DA1 code, true table" in capsys.readouterr().out


DECLARED = {
    "regions": [
        *TABLES["regions"],
        {
            "kind": "records",
            "labels": ["voice"],
            "addr": 0x30,
            "size": 6,
            "count": 2,
            "stride": 3,
            "fields": [
                {"labels": ["lo"], "offset": 0},
                {"labels": ["ctl"], "offset": 2},
            ],
        },
        {
            "kind": "addr_table",
            "labels": ["pat"],
            "addr": 0x40,
            "size": 2,
            "count": 2,
            "hi": 0x42,
        },
        {
            "kind": "parallel",
            "labels": [["a"], ["b"]],
            "addrs": [0x10, 0x14],
            "addr": 0x10,
        },
    ],
    "blocks": [{"labels": ["clear"], "addr": 0x30, "size": 8}],
}


def test_declared_layout_of_the_truth():
    """Each truth table is a declared table of its record stride, fields and addressed views,
    an address table its two halves, a parallel group none; the blocks carry over."""
    got = tabletruth.declared(DECLARED)
    assert [(t["start"], t["end"], t["stride"], t["name"]) for t in got["tables"]] == [
        (0x10, 0x14, 1, "a"),
        (0x14, 0x20, 1, "b"),
        (0x30, 0x36, 3, "voice"),
        (0x40, 0x42, 1, "pat_lo"),
        (0x42, 0x44, 1, "pat_hi"),
    ]
    assert got["tables"][2]["fields"] == [
        {"offset": 0, "name": "lo"},
        {"offset": 2, "name": "ctl"},
    ]
    assert [(v["start"], v["end"], v["name"]) for v in got["tables"][1]["views"]] == [
        (0x16, 0x20, "wide"),
        (0x18, 0x1C, "narrow"),
    ]
    assert got["blocks"] == [{"start": 0x30, "end": 0x38}] and "overruns" not in got


def test_declared_overruns_are_the_reads_past_a_sites_true_table():
    """A site reading past its true table (the narrowest view holding its base) is a declared
    overrun of it; a site inside its table, in a block or in no table is none."""
    sites = {
        (1, False): (0x19, 0x19, 0x1C),
        (2, False): (0x10, 0x10, 0x13),
        (3, True): (0x30, 0x30, 0x37),
        (4, False): (0x60, 0x60),
    }
    got = tabletruth.declared(DECLARED, sites)
    assert got["overruns"] == [{"pc": 1, "store": False, "table": 0x18}]


def test_export_declares_play_sites(monkeypatch, tmp_path, capsys):
    """``export`` writes a tune's truth with the overruns of play's sites, a layout
    deity-informant reads."""
    lay = _layout_of({(0x6398, False): (0x6D35, [1, 2, 0x6C])})
    monkeypatch.setattr(tabletruth, "tune_layout", lambda tune: lay)
    got = _main_ghouls("export", tmp_path)
    assert got == tabletruth.export("ghouls")
    [over] = got["overruns"]
    assert (over["pc"], over["table"]) == (0x6398, 0x6D35)
    assert "1 overruns" in capsys.readouterr().out
    decl = extents.Declaration.from_json(got)
    assert len(decl.tables) == len(got["tables"]) and decl.overruns == {
        (0x6398, False): 0x6D35
    }
