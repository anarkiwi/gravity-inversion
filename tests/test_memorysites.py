"""Certified semantic readings of generated C, including address-only evidence."""

import json

from sidlifter import (
    discovery,
    lifttriage,
    memorysites,
    residue,
    stages,
    why,
)


def test_indexed_voice_load(tmp_path):
    """The SID write and the RAM read share X across the three hardware voices."""
    stages.snapshot(residue.fuzz_psid("fuzz-indx-2"), tmp_path)
    path = tmp_path / stages.C
    sites = [
        s for s in discovery.scan(path) if s.get("reason") == "load/shared-voice-index"
    ]
    assert sorted(s["readers"] for s in sites) == [[0x107B], [0x108F]]
    (site,) = (s for s in sites if s["readers"] == [0x108F])
    assert "SID_V_PW_HI" in lifttriage.diagnosis(site)
    line, col = site["position"]
    query = f"load:{line}:{col}"
    assert any(query in s for s in lifttriage.queries(dict(site, path=str(path))))
    diagnostic = why.Why(stages.Snapshot(tmp_path))
    result = diagnostic.answer(query)
    item = diagnostic.answer("addr:0x3047")
    (field,) = (r for r in item["chain"] if r["link"] == "allocation")
    assert field["offset"] == 1
    by_name = diagnostic.answer(f"name:{field['c']}")
    assert {
        a
        for row in by_name["chain"]
        if row["link"] == "access_range"
        for a in row["addresses"]
    } == {0x3040, 0x3047, 0x304E}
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


def test_mapped_reads_need_a_unique_location_and_region():
    """A shared statement or overlapping reader set cannot resolve a source instruction."""
    code = """int f(void) {
    int a = memory_1[1];
    int b = memory_1[1]+memory_1[2];
    memory_1[3]=a;
    return a + b + read_memory_1_at(0, 4);
}"""
    info = {
        "memory": {"memory_1": (32, 39)},
        "source_maps": {
            None: {
                2: ['"0x1000"', '"0x1001"'],
                3: ['"0x1000"'],
                4: ['"0x1000"'],
                5: ['"0x1002"'],
            }
        },
    }
    report = {
        "sites": [
            {"pc": pc, "addresses": addresses, "store": False}
            for pc, addresses in ((4096, [33]), (4097, [34]), (4098, [36, 40]))
        ]
    }
    assert not list(memorysites.mapped_reads(code, info, report))
    report["sites"][2]["addresses"] = [36]
    assert list(memorysites.mapped_reads(code, info, report)) == [
        ((5, 20, "read_memory_1_at"), 4098)
    ]


def test_state_reads_require_the_member_and_exact_byte():
    """Only a declared state member with the right stride witnesses a load."""
    code = "int f(void) { return mlir_state.lane[1] + other.lane[0]; }"
    info = {
        "memory": {"lane": (32, 46)},
        "strides": {"lane": 7},
        "state": {"members": ["lane"]},
        "source_maps": {None: {1: ['"0x1000"', '"0x1001"']}},
    }
    report = {
        "sites": [
            {"pc": 4096, "addresses": [39], "store": False},
            {"pc": 4097, "addresses": [36], "store": False},
        ]
    }
    assert list(memorysites.mapped_reads(code, info, report)) == [
        ((1, 22, "mlir_state.lane"), 4096)
    ]
    info["state"]["members"] = []
    assert not list(memorysites.mapped_reads(code, info, report))


def test_holes_in_a_logical_window_have_no_physical_offset():
    """A shared address may map to a different element in each state."""
    info = {
        "memory": {"sparse": (10, 20), "stream": (10, 20)},
        "indices": {"sparse": [10, 13, 20]},
        "windows": {"stream": {0: (10, 13), 1: (12, 14), 2: (17, 20)}},
    }
    assert not list(why.allocations(info, 16))
    assert [text for _, text in why.allocations(info, 13)] == [
        "sparse[1]",
        "stream[3] in state 0",
        "stream[1] in state 1",
    ]
