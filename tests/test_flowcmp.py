"""Compare structured and labelled C flow graphs."""

from unittest.mock import patch
import json

import networkx as nx
import pytest
import deity_informant_emitc as emitc
from deity_informant_emitc import function

from sidlifter import flowcmp


def test_rewrites_swap_and_restore_the_reducer():
    """Even a failed translation must restore the default emitter."""
    schedule = function.schedule
    with patch.object(emitc, "emit") as compiler:
        with pytest.raises(RuntimeError), flowcmp.rewrites(False):
            emitc.emit("test", options=emitc.Options(group_state=True))
            raise RuntimeError
        compiler.assert_called_once_with(
            "test", options=emitc.Options(inline=False, outline=False, group_state=True)
        )
        assert emitc.emit is compiler and function.schedule is schedule


def test_edges_by_name_and_kind():
    """A multigraph's edges by node name and kind, parallel edges of other kinds apart."""
    g = nx.MultiDiGraph()
    g.add_edge("a", "b", kind="value")
    g.add_edge("a", "b", kind="control")
    assert flowcmp.edges(g) == {("a", "b", "value"), ("a", "b", "control")}


def _commando(capsys, out, form, *args):
    """Commando's CLI row for ``out`` and ``args``, after checking it exits 0 and the graph and
    machines of ``form`` have the reduced form's edge counts."""
    assert flowcmp.main([str(out), "commando", *args]) == 0
    row = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["commando"]
    for part in ("graph", "machines"):
        assert row[part][form] == row[part]["reduced"] > 0
    return row


@pytest.mark.slow
@pytest.mark.local_library
def test_commando_keeps_its_flow(tmp_path, capsys):
    """Commando's graph and machines have no edge one form has that the other lacks; the CLI
    says so and exits 0."""
    row = _commando(capsys, tmp_path, "raw", "--edges")
    for part in ("graph", "machines"):
        assert row[part]["edges"] == {"lost": [], "gained": []}
    assert (tmp_path / "commando" / "reduced" / "machines.dot").exists()
    raw, structured = (
        (tmp_path / "commando" / mode / "gen.c").read_text(encoding="utf-8")
        for mode in ("raw", "reduced")
    )
    assert raw.count("goto ") > structured.count("goto ")


@pytest.mark.slow
@pytest.mark.local_library
def test_split_keeps_flow_and_size(tmp_path, capsys):
    """Commando as translation units has the one file's graph and machines, and its PRG."""
    row = _commando(capsys, tmp_path, "split", "--against", "split")
    assert row["prg"]["split"] == row["prg"]["reduced"]
    assert (tmp_path / "commando" / "split" / "gen_play.c").exists()
