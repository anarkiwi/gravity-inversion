"""tools/cgengraph.py: the structuring graph of the C functions holding given instructions."""

import cgengraph
from constructs import ROOT, load

PSID = str(ROOT / load("incoherent")["psid"])


def _heads(argv, capsys):
    assert cgengraph.main([PSID, *argv]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-2].startswith("gotos ") and out[-1].startswith("loops ")
    return [l for l in out if l.startswith("== ")], out


def test_graph_of_the_functions_holding_a_pc(capsys):
    """Without ``--pc`` every function is dumped; with one, only those holding it, and none
    for an address no function holds; ``--ops`` lists each block's operations."""
    every, _ = _heads([], capsys)
    some, out = _heads(["--pc", "0x0AC7", "--ops"], capsys)
    none, _ = _heads(["--pc", "0x0001"], capsys)
    assert set(some) < set(every) and some and not none
    assert any(l.startswith("        ") for l in out)
