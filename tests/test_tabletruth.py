"""deity-informant's table extents against each curated tune's ground-truth tables
(``tunes/<tune>/tables.json``, ``tools/tabletruth.py``): every table play's indexed accesses reach
spans exactly one object, and every overrun is a read past its true table to its last entry.
"""

import functools
import json

import pytest

import tabletruth
from constructs import ROOT

TUNES = tuple(t for t in ("commando",) if tabletruth.truth_path(t).exists())

#: Tables whose extents differ from the truth today: ``(tune, start): verdict``.
KNOWN = {
    ("commando", 0x1476): "short",
    ("commando", 0x1479): "short",
    ("commando", 0x14A6): "late",
    ("commando", 0x14C6): "late",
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
            if r["count"] > 1 and "target_of" not in r:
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
