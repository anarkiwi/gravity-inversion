"""Certified semantic readings of generated C, including address-only evidence."""

import json

import discovery
import lifttriage
import memorysites
import residue
import stages
import why


def test_indexed_voice_load(tmp_path):
    """The SID write and the RAM read share X across the three hardware voices."""
    stages.snapshot(residue.fuzz_psid("fuzz-indx-2"), tmp_path)
    path = tmp_path / stages.C
    (site,) = (
        s for s in discovery.scan(path) if s.get("reason") == "load/shared-voice-index"
    )
    assert site["readers"] == [0x108F]
    assert "SID_V_PW_HI" in lifttriage.diagnosis(site)
    line, col = site["position"]
    query = f"load:{line}:{col}"
    assert any(query in s for s in lifttriage.queries(dict(site, path=str(path))))
    result = why.Why(stages.Snapshot(tmp_path)).answer(query)
    (read,) = (r["site"] for r in result["chain"] if r["link"] == "memory-read")
    assert read["extent"]["stride"] == 7
    assert read["sinks"][0]["shared_index"] == [
        {"voice": v, "address": 0x3040 + v * 7} for v in range(3)
    ]


def test_address_only_matches_preserve_ambiguity(tmp_path):
    """Several instructions can read the same field. A store is not a reader."""
    path = tmp_path / "raw.c"
    path.write_text("unsigned char R0[4]; int f(void) { R0[2] = 4; return R0[1]; }")
    path.with_suffix(".h").write_text("#define R0_ORG 4096\n#define R0_LEN 4\n")
    site = {
        "store": False,
        "addresses": [4097, 4098],
        "sinks": [],
        "extent": {"base": 4096, "stride": 1},
    }
    report = {
        "sites": [
            dict(site, pc=1),
            dict(site, pc=2),
            dict(site, pc=3, store=True),
            dict(site, pc=4, bank=1),
        ],
        "splits": [{"low": 4096, "high": 4100}],
        "scratch": [4097],
        "patches": [{"pc": 4096, "address": 4097, "offset": 1}],
    }
    memorysites.sidecar(path).write_text(json.dumps(report))
    (row,) = (s for s in discovery.scan(path) if s["kind"] == "semantic-read")
    assert row["reason"] == "address/split-table"
    assert row["readers"] == [1, 2] and row["position"] is None
    assert "Same address only" in lifttriage.diagnosis(row)
    assert [r["link"] for r in memorysites.at_address(report, 4097)] == [
        "memory-read",
        "memory-read",
        "scratch",
        "patch",
    ]
    memorysites.save(path, None)
    assert not list(discovery.scan(path))
