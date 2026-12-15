"""Tests for tools/mirrors.py: the overrun mirrors of the sample PSID's lift."""

import mirrors


def test_report_lines():
    """Clamped sites, each span's view or its absence, and the unmirrored stores."""
    info = {
        "extents": {
            "clamps": [
                {"site": "R$10E1", "clamped": True},
                {"site": "R$1097", "clamped": False},
            ]
        },
        "unmirrored": [0x1017],
    }
    seen = [(0x139F, 0x1487, 0x1473, "table6"), (0x13A2, 0x1472, 0x1460, None)]
    assert mirrors.lines(info, seen + seen[:1]) == [
        "clamped: R$10E1",
        "span $139F-$1487 to $1473: table6",
        "span $13A2-$1472 to $1460: no view",
        "unmirrored: $1017",
    ]


def test_main_mirrors_every_store(sample_psid, tmp_path, capsys):
    """The sample tune's lift mirrors each store its tables' reads reach, through a view."""
    psid = tmp_path / "t.sid"
    psid.write_bytes(sample_psid)
    assert mirrors.main([str(psid)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("clamped: R$") and out[-1] == "unmirrored: -"
    spans = [line for line in out if line.startswith("span ")]
    assert spans and not any(line.endswith("no view") for line in spans)
