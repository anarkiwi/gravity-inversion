"""Tests for tools/mirrors.py: the overrun mirrors of the sample PSID's lift."""

import mirrors


def test_report_lines():
    """Clamped sites, each mirror's span, store and view or its absence, and the unmirrored
    stores."""
    mirror = {"span": [0x139F, 0x1487], "bytes": [0x1473, 0x1473], "store": 0x1010}
    info = {
        "extents": {
            "clamps": [
                {"site": "R$10E1", "clamped": True},
                {"site": "R$1097", "clamped": False},
            ],
            "mirrors": [mirror | {"view": "table6"}, mirror | {"view": None}],
        },
        "unmirrored": [0x1017],
    }
    assert mirrors.lines(info) == [
        "clamped: R$10E1",
        "span $139F-$1487 store $1010 of $1473-$1473: table6",
        "span $139F-$1487 store $1010 of $1473-$1473: no view",
        "unmirrored: $1017",
    ]


def test_main_leaves_no_store_unmirrored(sample_psid, tmp_path, capsys):
    """The sample tune's lift clamps its reads past their tables and leaves no store unmirrored:
    each mirror it makes is written through a view."""
    psid = tmp_path / "t.sid"
    psid.write_bytes(sample_psid)
    assert mirrors.main([str(psid)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("clamped: R$") and out[-1] == "unmirrored: -"
    assert not any(line.endswith("no view") for line in out if line.startswith("span "))
