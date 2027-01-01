"""Quality metrics from portable C and opaque MLIR locations."""

from types import SimpleNamespace

from sidlifter import (
    emitmetrics,
    emission,
)
from sidlifter.residue import Site

CODE = """void f(void);
void f(void) {
    if (x) goto done;
    switch (x) { case 1: x++; }
done:
    return;
}
void g(void) { goto done; done: return; }
"""


def test_metrics_respect_functions_and_mixed_locations():
    """A callsite counts its instruction, and a mixed line has no unique endpoint."""
    info = {
        "provenance": {"functions": {"f": {}, "g": {}}},
        "source_maps": {
            None: {
                3: ('callsite("0x1200" at "0x4500")',),
                4: ('"0x1210"', "unknown"),
                5: ('"0x1220"', '"0x1221"'),
                8: ("unknown",),
            }
        },
    }
    emitmetrics.annotate(CODE, info)
    assert emitmetrics.spans(CODE) == {"f": (2, 7), "g": (8, 8)}
    assert info["provenance"]["functions"] == {
        "f": {
            "pcs": [0x1200, 0x1210, 0x1220, 0x1221],
            "transfers": [(3, "done", 0x1200, None)],
            "switch_lines": [4],
        },
        "g": {"pcs": [], "transfers": [(8, "done", None, None)], "switch_lines": []},
    }


def test_split_unit_numbers_are_local():
    """The state unit has no mapped functions, and each unit starts at line one."""
    units = {"a.c": "void f(void) {}", "b.c": "void g(void) {}", "state.c": ""}
    info = {
        "provenance": {"functions": {"f": {}, "g": {}}},
        "source_maps": {"b.c": {1: ('"0x1100"',)}, "a.c": {1: ('"0x1000"',)}},
    }
    emitmetrics.annotate(units, info)
    assert {k: f["pcs"] for k, f in info["provenance"]["functions"].items()} == {
        "f": [0x1000],
        "g": [0x1100],
    }


def test_goto_evidence():
    """A known edge is excluded only if the construct map includes it."""
    fn = {
        "entry": 16,
        "transfers": [(2, "a", 21, 22), (4, "b", 0, None), (5, "c", None, 28)],
    }
    prov = {"functions": {"f": fn}, "gotos": [[1, 2], [1, 2]]}
    assert emission.gotos(prov, {(21, 22)}, Site) == [
        Site("goto", 0, "f:4 goto b"),
        Site("goto", 1, "goto $0002"),
        Site("goto", 28, "goto $001C from no instruction"),
    ]


def test_mapped_control_evidence():
    """Do not choose an instruction for an ambiguously mapped call."""
    source = """void helper(void) {}
void caller(int a, int b) {
   while (a) {
       if (a && b) helper();
       helper();
       switch (a) { case 3: return; }
   }
}
"""
    info = {
        "source_maps": {
            None: {
                3: ['"0x1010"'],
                4: ['"0x1011"', '"0x1012"'],
                5: ['"0x1013"'],
                6: ['"0x1016"'],
            }
        },
        "provenance": {
            "functions": {"helper": {"entry": 0x2000}, "caller": {"entry": 0x1010}}
        },
    }
    got = emitmetrics.control_evidence(source, info)
    assert got["functions"]["helper"]["calls"] == [(0x1013, 0x2000)]
    assert got["conditions"] == [[0x1011, 0x1012]]
    assert got["loops"] == [0x1010]
    assert got["switches"] == [0x1016]


def test_only_certified_sparse_accesses():
    """Require complete certification and a unique owner for all addresses."""
    info = {
        "provenance": {"functions": {"play": {"pcs": [16, 17]}}},
        "memory": {"buf": (1, 8)},
        "source_maps": {None: {4: ['"tables:3"("0x10")']}},
        "table_accesses": {3: (True, (16,))},
    }
    facts = SimpleNamespace(
        certificates=({"exact": {"claim": "exact"}},),
        slots={(16, True, 0): frozenset({1, 2, 5, 7, 8})},
        banks={},
        accesses={
            (16, True): frozenset({1, 2, 5, 7, 8}),
            (17, False): frozenset({1, 2}),
            (15, False): frozenset({1, 4}),
        },
    )
    assert list(emission.held_sites(facts, info)) == [
        {
            "construct": "table-write",
            "pcs": [16],
            "c": "buf",
            "exact_runs": [(1, 2), (5, 5), (7, 8)],
        }
    ]
    info["memory"]["other"] = (0, 9)
    assert not list(emission.held_sites(facts, info))
    del info["memory"]["other"]
    facts.banks[16] = {1, 2}
    assert not list(emission.held_sites(facts, info))
    facts.banks.clear()
    facts.slots[16, True, 1] = frozenset({4})
    assert not list(emission.held_sites(facts, info))
    del facts.slots[16, True, 1]
    info["source_maps"][None][5] = ['"tables:3"("0x10")']
    assert not list(emission.held_sites(facts, info))
    del info["source_maps"][None][5]
    info["table_accesses"][3] = True, (16, 18)
    assert not list(emission.held_sites(facts, info))
    info["table_accesses"][3] = True, (16,)
    facts.certificates += ({},)
    assert not list(emission.held_sites(facts, info))


def test_indexed_access_wrap_and_ownership():
    """A 16-bit helper may reach either side of zero via the sum."""

    def literal(n):
        return {"kind": "IntegerLiteral", "value": str(n), "type": {"qualType": "int"}}

    info = {"memory": {"memory_2": (0, 15)}}
    args = [literal(65535), literal(3)]
    assert emission.indexed("read_memory_2_at", args, info) == (2, 2, False)
    assert emission.indexed("store_memory_2_at_", args + [literal(6)], info) == (
        2,
        2,
        True,
    )
    assert emission.indexed("read_memory_1_at", args, info) is None
    assert emission.indexed("read_memory_2", args, info) is None


def test_fused_origins_skip_each_caller():
    """Both leaf instructions contribute even with nested caller locations."""
    mapping = {
        1: [
            'fused[callsite("0x1000" at callsite("0x1201" at "0x1234")), '
            'callsite("0x1004" at "0x1300")]'
        ]
    }
    assert emitmetrics.origins(mapping) == {1: {0x1000, 0x1004}}


def test_outlined_region_has_original_owner():
    """Transfers in a helper still belong to the function it was taken from."""
    owner = {"pieces": ["g"]}
    info = {
        "provenance": {"functions": {"f": owner}},
        "source_maps": {None: {3: ['"0x12"'], 8: ['"0x13"']}},
    }
    emitmetrics.annotate(CODE, info)
    assert owner["pcs"] == [18, 19]
    assert owner["switch_lines"] == [4]
    assert [row[0] for row in owner["transfers"]] == [3, 8]


def test_cycles_and_folded_dispatch():
    """A loop survives an optimized-away head, and a merged switch serves both copies."""
    info = {
        "paths": {"edges": [(10, 11), (11, 12), (12, 11), (12, 14)]},
        "entry": 10,
        "source_maps": {None: {2: ['"0xc"'], 4: ['"0xe"']}},
        "provenance": {"functions": {"f": {"copy_pcs": {14: [14, 24]}}}},
    }
    source = "void f(void) { for (;;) {\n work();\n }\n switch(x) {default:return;} }"
    result = emitmetrics.control_evidence(source, info)
    assert result["loops"] == [11]
    assert result["switches"] == [14, 24]
    info["paths"]["edges"].remove((12, 11))
    assert not emitmetrics.control_evidence(source, info)["loops"]


def test_physical_membership():
    """Overlapping logical hulls can have holes despite covering an address."""
    info = {
        "memory": {"a": (1, 9), "b": (2, 6), "c": (3, 10)},
        "strides": {"a": 4},
        "indices": {"b": [2, 6]},
        "padding": {"c": [(4, 8)]},
    }
    assert [a for a in range(12) if emitmetrics.allocated(info, a)] == [
        1,
        2,
        3,
        5,
        6,
        9,
        10,
    ]


def test_nested_loop_pieces():
    """Only non-loop statements of the transitive continuation are part of the caller."""
    code = """void leaf(void) {
    run();
    while (more()) inner();
}
void part(void) { leaf(); }
void entry(void) { while (next()) part(); }
"""
    info = {
        "entry": 1,
        "provenance": {"functions": {"entry": {"pieces": ["leaf", "part"]}}},
        "source_maps": {None: {2: ['"0xA"'], 3: ['"0xB"']}},
        "paths": {"edges": [(1, 10), (10, 11), (11, 11), (11, 12), (12, 10)]},
    }
    assert emitmetrics.control_evidence(code, info)["loops"] == [10, 11]


def test_loop_condition_precedes_latch():
    """A branch to the outer latch disambiguates inlined reads from an inner loop."""
    code = """void play(void) {
    for (;;) {
        use();
    }
}
"""
    info = {
        "entry": 1,
        "provenance": {"functions": {"play": {"entry": 1}}},
        "source_maps": {None: {2: ['"0x5"'], 3: ['"0x2"', '"0x3"']}},
        "paths": {
            "edges": [(1, 2), (2, 3), (3, 4), (4, 3), (4, 5), (5, 6), (5, 7), (6, 2)]
        },
    }
    assert emitmetrics.control_evidence(code, info)["loops"] == [2]
