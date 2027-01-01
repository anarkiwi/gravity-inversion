"""sidlifter/cgengraph.py: the structuring graph of the C functions holding given instructions."""

from pypsid import write_psid

from sidlifter import cgengraph


def _heads(sid, argv, capsys):
    assert cgengraph.main([str(sid), *argv]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-2].startswith("gotos ") and out[-1].startswith("loops ")
    return [l for l in out if l.startswith("== ")], out


def test_graph_of_the_functions_holding_a_pc(tmp_path, capsys):
    """Without ``--pc`` every function is dumped; with one, only those holding it, and none
    for an address no function holds; ``--ops`` lists each block's operations."""
    sid = tmp_path / "test.sid"
    sid.write_bytes(
        write_psid(
            load=0x1000,
            init=0x1000,
            play=0x1006,
            image=bytes.fromhex("a9058d0020 60 ad0020 8d00d4 ee0020 60"),
        )
    )
    every, _ = _heads(sid, [], capsys)
    some, out = _heads(sid, ["--pc", "0x1006", "--ops"], capsys)
    none, _ = _heads(sid, ["--pc", "0x0001"], capsys)
    assert set(some) < set(every) and some and not none
    assert any(l.startswith("        ") for l in out)
