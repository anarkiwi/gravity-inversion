"""Certified table views and their store overlap."""

from pypsid import write_psid

from sidlifter import mirrors


def test_report_lines():
    """Partial overlap is distinct from a read beyond the address space."""
    mirror = {
        "span": [0x139F, 0x1487],
        "bytes": [0x1473, 0x1473],
        "pc": 0x1010,
        "load": 0x10E1,
    }
    report = {
        "mirrors": [
            mirror | {"always": True},
            mirror | {"always": False, "bytes": [0x1473, 0x1490]},
        ],
        "unmirrorable": [0x1017],
    }
    assert mirrors.lines(report) == [
        "span $139F-$1487 read $10E1 store $1010 of $1473-$1473: whole",
        "span $139F-$1487 read $10E1 store $1010 of $1473-$1490: partial",
        "reads past address space: $1017",
    ]


def test_main_in_range(tmp_path, capsys):
    """Init and a single counter need no out-of-range view."""
    psid = tmp_path / "t.sid"
    psid.write_bytes(
        write_psid(load=0x1000, init=0x1000, play=0x1001, image=b"\x60\xee\x00\x20\x60")
    )
    assert mirrors.main([str(psid)]) == 0
    assert capsys.readouterr().out.splitlines() == ["reads past address space: -"]
