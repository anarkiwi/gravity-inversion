"""The reducer harness's Python tools: sidlifter/gi_keys.py and sidlifter/gi_table.py."""

import json

from sidlifter import (
    gi_keys,
    gi_table,
)
from sidlifter.constructs import ROOT


def test_metrics_read_this_repos_ratchet():
    """The metrics are this repository's virtuous-cycles ratchets."""
    m = gi_keys.metrics(ROOT)
    assert {"readability", "prg"} <= set(m)


def test_tolerance_takes_the_loosest_matching_glob():
    """A key's tolerance is the loosest of the globs matching it, else none."""
    table = {"*:size": 0.1, "commando:*": 0.2, "ghouls:goto": 0.5}
    assert gi_keys.tolerance("commando:size", table) == 0.2
    assert gi_keys.tolerance("emomyst:size", table) == 0.1
    assert gi_keys.tolerance("emomyst:goto", table) == 0


def test_compare_flags_growth_past_tolerance_and_missing_keys():
    """A key is worse where it grows past its tolerance, or is missing on either side."""
    base = {"a:size": 100, "a:goto": 2, "gone": 1, "same": 5}
    new = {"a:size": 105, "a:goto": 3, "same": 5, "added": 1}
    rows = {
        k: (b, n, worse)
        for k, b, n, _, worse in gi_keys.compare(base, new, {"*:size": 0.1})
    }
    assert rows == {
        "a:size": (100, 105, False),
        "a:goto": (2, 3, True),
        "gone": (1, None, True),
        "added": (None, 1, True),
    }


def test_report_says_whether_any_run_is_worse(capsys):
    """The report counts the differing keys of each run and says whether any is worse."""
    got = [{"k": 1}, {"k": 1}, {"k": 0}]
    assert gi_keys.report("base", ["same", "better"], got, {}) is False
    assert "base -> better: 1 keys differ" in capsys.readouterr().out
    assert gi_keys.report("base", ["worse"], [{"k": 1}, {"k": 2}], {}) is True


def test_measure_reads_status_prg_and_liftcheck(tmp_path):
    """A tune's row reads its status, PRG size and liftcheck measures, '-' where absent."""
    (tmp_path / "status.txt").write_text("ghouls: check OK\nghouls: liftcheck FAILED\n")
    (tmp_path / "prg.json").write_text(json.dumps({"ghouls": 4096}))
    (tmp_path / "ghouls.liftcheck.json").write_text(json.dumps({"lift": {"goto": 0}}))
    got = gi_table.measure(ROOT, tmp_path, "ghouls")
    assert got["check"] == "OK" and got["liftcheck"] == "FAILED"
    assert got["prg"] == 4096 and got["play_goto"] == 0 and got["play_cognitive"] == "-"
    assert got["goto"] == "-" and gi_table.status(tmp_path, "commando", "check") == "-"


def test_table_has_a_column_per_measure_and_run():
    """The table has a column per measure and run and a row per tune, sorted."""
    row = {k: i for i, (_, k) in enumerate(gi_table.COLUMNS)}
    lines = gi_table.table({("emomyst", "a"): row, ("commando", "a"): row}, ["a"])
    assert lines[0].startswith("| tune | gotos a | cognitive a |")
    assert [line.split(" | ")[0] for line in lines[2:]] == ["| commando", "| emomyst"]
