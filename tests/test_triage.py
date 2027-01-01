"""sidlifter/stages.py, sidlifter/why.py and sidlifter/stagediff.py on generated fuzz players:
one whose synthetic run alone executes a skipped block, one with a branch side synth leaves
open, and one whose self-modifying copies fold.
"""

import hashlib
import json
import pickle
import shutil
from types import SimpleNamespace

import pytest

from sidlifter import (
    residue,
    stagediff,
    stages,
    transliterate,
    why,
)

SKIP, VFLAG, SMC = "fuzz-skip-0", "fuzz-vflag-0", "fuzz-smc-1"
#: The skipped block of `SKIP`: its branch, its first instruction and its store.
BRANCH, BLOCK, STORE = 0x104F, 0x1051, 0x1057
#: A field `SKIP`'s song stores and its skipped block stores too, and a table of constants.
FIELD, TABLE = 0x3040, 0x3000
#: A variable and a constant the lift of `SKIP` keeps.
VARIABLE, CONSTANT = 0x3060, 0x3020


@pytest.fixture(scope="module", name="snaps")
def fixture_snaps(tmp_path_factory):
    """``{name: (PSID, snapshot directory)}`` of the players, `SKIP` also without synth."""
    root = tmp_path_factory.mktemp("stages")
    got = {}
    for name in (SKIP, VFLAG, SMC):
        psid = residue.fuzz_psid(name)
        stages.snapshot(psid, root / name)
        got[name] = (psid, root / name)
    stages.snapshot(got[SKIP][0], root / "plain", synthetic=False)
    got["plain"] = (got[SKIP][0], root / "plain")
    return got


def answer(snaps, name, query):
    """`why`'s record of `query` over the snapshot `name`."""
    return why.Why(stages.Snapshot(snaps[name][1])).answer(query)


def links(rec, kind):
    """The links of `kind` in answer `rec`."""
    return [x for x in rec["chain"] if x["link"] == kind]


def test_snapshot_holds_every_stage_of_the_real_lift(snaps):
    """The files are the lift's own products: the same C, facts, constructs and states."""
    psid, out = snaps[SKIP]
    names = {p.name for p in out.iterdir()}
    assert names == {
        "because.json",
        "cells.json",
        "facts.json",
        "facts.pkl",
        "info.json",
        "layout.json",
        "lift.c",
        "lift.h",
        "lift.memory.json",
        "stamp.json",
        "states.json",
        "synth.pkl",
    }
    c, h, info = transliterate.transliterate(psid, stages.HEADER)
    assert (out / "lift.c").read_text("utf-8") == c
    assert (out / "lift.h").read_text("utf-8") == h
    snap = stages.Snapshot(out)
    facts, summary = snap.pickle("facts.pkl"), snap.json("facts.json")
    assert {tuple(k) for k in summary["song"]["executed"]} == {
        (pc,) for pc in facts.executed
    }
    assert summary["song"]["access"] == sorted(
        [pc, int(store), addr]
        for (pc, store), addrs in facts.accesses.items()
        for addr in addrs
    )
    assert not any(isinstance(row[1], bool) for row in summary["song"]["access"])
    assert [BLOCK] in summary["joined"]["executed"]
    assert [BLOCK] not in summary["song"]["executed"]
    assert [BRANCH, BLOCK, "closed"] in [s[:3] for s in summary["sides"]]
    saved = snap.json("info.json")
    assert saved["schema"] == 1
    assert saved["memory"] == {k: list(v) for k, v in info["memory"].items()}
    assert saved["source_maps"]["None"] == {
        str(k): list(v) for k, v in info["source_maps"][None].items()
    }
    assert [s["label"] for s in snap.json("states.json")] == [0]
    stamp = snap.json("stamp.json")
    assert stamp["sid"] == hashlib.sha256(psid).hexdigest() and stamp["synthetic"]
    assert set(stamp["lifter"]) >= {
        "deity-informant",
        "deity-informant-memory",
        "deity-informant-evidence",
    }
    assert snap.json("because.json")["records"][str(FIELD)]["class"] == "field"
    assert FIELD in snap.json("layout.json")["objects"][2].values()


def test_snapshot_without_synth_holds_the_song_facts_alone(snaps):
    """No synth result, no joined facts, no sides; the model is still there."""
    snap = stages.Snapshot(snaps["plain"][1])
    assert not (snap.path / "synth.pkl").exists() and snap.pickle("synth.pkl") is None
    summary = snap.json("facts.json")
    assert summary["joined"] is None and summary["sides"] == []
    assert snap.json("stamp.json")["synthetic"] is False
    held = {"mode": "forever", "calls": None, "why": "default"}
    assert snap.json("stamp.json")["scope"] == summary["scope"] == held
    assert snap.json("because.json")["records"][str(FIELD)]["class"] == "field"


def test_replacing_snapshot_without_synth_drops_old_origins(snaps, tmp_path):
    """Reusing an output directory must give the same origins as a fresh lift."""
    path = shutil.copytree(snaps[SKIP][1], tmp_path / "reused")
    stages.snapshot(snaps[SKIP][0], path, synthetic=False)
    assert not (path / stages.SYNTH_PKL).exists()
    rec = why.Why(stages.Snapshot(path)).answer(f"pc:{BLOCK}")
    assert rec["origin"] == "none"


def test_stages_cli_writes_a_snapshot_or_says_why_not(snaps, tmp_path, capsys):
    """Exit 0 with the names written; 2 with one line for a song or file it cannot lift."""
    sid = tmp_path / "t.sid"
    sid.write_bytes(snaps[SKIP][0])
    assert stages.main([str(sid), "--out", str(tmp_path / "s"), "--song", "0"]) == 0
    names, scope = capsys.readouterr().out.splitlines()
    assert names.split()[1:] == sorted(p.name for p in (tmp_path / "s").iterdir())
    assert scope == "scope forever (default)"
    assert stages.main([str(sid), "--out", str(tmp_path / "t"), "--song", "7"]) == 2
    said = capsys.readouterr().err.splitlines()[-1]
    assert said == "stages.py: no song 7: the header has [0]"
    sid.write_bytes(b"junk")
    assert stages.main([str(sid), "--out", str(tmp_path / "u")]) == 2
    assert capsys.readouterr().err.splitlines()[-1].startswith("stages.py: ")


@pytest.mark.parametrize("keep_song", [True, False])
def test_lift_and_synthetic_origins_survive_missing_pickles(snaps, tmp_path, keep_song):
    """A song-only cache cannot describe the side that reached the extra store."""
    original = stages.Snapshot(snaps[SKIP][1])
    path = shutil.copytree(original.path, tmp_path / "portable")
    (path / stages.SYNTH_PKL).unlink()
    if not keep_song:
        (path / stages.FACTS_PKL).unlink()
    saved = stages.Snapshot(path)
    rec = why.Why(saved).answer(hex(FIELD))
    stores = {
        f["element"]["pc"]: f for f in links(rec, "fact") if f["element"].get("store")
    }
    assert stores[STORE]["origin"] == "synthetic" and stores[STORE]["joined"]
    assert stores[0x1067]["origin"] == "song"
    assert rec["needs"] == ["synth.pkl"]
    assert stagediff.compare(original, saved)["first"] is None


def test_a_snapshot_reads_back_what_it_can(tmp_path):
    """A directory without a lift is refused; absent, broken and unloadable files differ."""
    with pytest.raises(stages.Bad, match="no snapshot"):
        stages.Snapshot(tmp_path)
    (tmp_path / "info.json").write_text("{", "utf-8")
    snap = stages.Snapshot(tmp_path)
    with pytest.raises(stages.Bad, match="info.json"):
        snap.json("info.json")
    assert snap.json("absent.json", 3) == 3 and snap.text("absent.c") == ""
    (tmp_path / "facts.pkl").write_bytes(b"not a pickle")
    assert snap.pickle("facts.pkl") is None
    assert stages.has("no_such_module") is None
    assert stages.has("json", "no_such_name") is None


def test_queries_name_an_address_a_pc_a_line_copies_or_a_c_name():
    """A number alone is an address, anything else a C name; a form takes a number."""
    assert why.parse("0x1209") == why.parse("$1209") == why.parse("addr:4617")
    assert why.parse("pc:$1051") == ("pc", BLOCK)
    assert why.parse("S_208") == ("name", "S_208")
    assert why.parse("name:12") == ("name", "12")
    assert why.parse("trap(1)") == ("name", "trap(1)")
    with pytest.raises(stages.Bad, match="takes a number"):
        why.parse("fold:f1")


def test_a_variable_is_named_by_its_allocation(snaps):
    """The C's name of the byte and the rule that keeps it."""
    rec = answer(snaps, SKIP, hex(VARIABLE))
    (allocation,) = links(rec, "allocation")
    assert rec["is"] == f"$3060 is {allocation['c']}[0]"
    assert rec["origin"] == "song"
    assert any(r["element"]["store"] for r in links(rec, "fact"))


def test_a_field_is_traced_to_its_stores(snaps, capsys, monkeypatch):
    """The rule that keeps it, deity-informant-memory's class, each access and the song as the
    origin of a
    field, on a stack without deity_informant_evidence's fact sources."""
    real = stages.has
    monkeypatch.setattr(
        stages, "has", lambda m, n=None: None if n == "Sources" else real(m, n)
    )
    rec = answer(snaps, SKIP, hex(FIELD))
    assert rec["origin"] == "song" and links(rec, "allocation")[0]["offset"] == 0
    assert links(rec, "memory")[0]["class"] == "field"
    by = {(f["element"]["pc"], f["element"]["store"]): f for f in links(rec, "fact")}
    assert by[(STORE, True)]["origin"] == "synthetic" and by[(STORE, True)]["joined"]
    assert "needs deity-informant-evidence 0.1.0" in by[(STORE, True)]["text"]
    assert by[(0x1067, True)]["origin"] == "song"
    assert "song state 0" in by[(0x1067, True)]["text"]
    assert rec["needs"] == ["deity-informant-evidence 0.1.0"]
    out = str(snaps[SKIP][1])
    assert why.main([out, hex(FIELD), "--expect", "song"]) == 0
    assert capsys.readouterr().out.splitlines()[-3:] == [
        "origin song",
        "scope forever (default)",
        "needs deity-informant-evidence 0.1.0",
    ]
    assert why.main([out, hex(FIELD), "--expect", "synthetic", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["expected"] == "synthetic"


def test_a_constant_and_an_untouched_byte_say_what_they_are(snaps):
    """A byte no store takes is a constant by its loads; one nothing takes has no origin."""
    rec = answer(snaps, SKIP, str(CONSTANT))
    (allocation,) = links(rec, "allocation")
    assert rec["is"] == f"$3020 is {allocation['c']}[0]"
    assert rec["origin"] == "song"
    assert not any(f["element"]["store"] for f in links(rec, "fact"))
    rec = answer(snaps, SKIP, "0x2FFF")
    assert rec["origin"] == "none" and links(rec, "fact") == []
    assert links(rec, "unaccessed")[0]["addr"] == 0x2FFF


def test_code_only_a_synthetic_run_executes_ends_in_a_synthetic_origin(snaps):
    """With synth the block is synthetic; without, the same pc is a deopt no run takes."""
    rec = answer(snaps, SKIP, f"pc:{BLOCK}")
    assert rec["origin"] == "synthetic"
    assert [f["kind"] for f in links(rec, "fact")] == ["access", "executed"]
    rec = answer(snaps, "plain", f"pc:{BLOCK}")
    assert rec["origin"] == "none" and links(rec, "side") == []
    assert links(rec, "construct")[0]["edge"] == [BRANCH, BLOCK]


def test_a_deopt_is_traced_to_the_side_synth_left_open(snaps, capsys):
    """By C name, by pc and by line: the trap, its untaken edge and synth's outcome."""
    by_name = answer(snaps, VFLAG, "trap(1)")
    trap = links(by_name, "construct")[0]
    assert trap["construct"] == "deopt" and trap["rule"] == "unrun"
    assert links(by_name, "side")[0]["outcome"] == "open"
    assert links(by_name, "fact")[0]["kind"] == "edge" and by_name["origin"] == "none"
    for query in (f"pc:{trap['pcs'][0]}", f"line:{trap['lines'][0]}"):
        rec = answer(snaps, VFLAG, query)
        assert links(rec, "construct")[0]["c"] == "trap(1)"
        assert links(rec, "function")[0]["entry"] == 0x103D
    out = str(snaps[VFLAG][1])
    assert why.main([out, "trap(1)", "--expect", "none"]) == 0
    assert "side $1089->$108B: open" in capsys.readouterr().out
    assert why.main([out, "line:999999"]) == 2
    assert why.main([out, "no_such_name"]) == 2
    assert capsys.readouterr().err.count("\n") == 2


def test_a_table_end_is_traced_to_the_sites_that_set_it(snaps):
    """The object's proof and the highest access of each site behind it."""
    rec = answer(snaps, SKIP, f"end:{FIELD + 7}")
    end = links(rec, "end")[0]
    assert rec["is"] == "$3040-$3054 ends at $3055" and end["kind"] == "range"
    facts = links(rec, "fact")
    assert facts and {f["role"] for f in facts} == {"end"}
    assert max(f["element"]["addr"] for f in facts) == 0x304E
    with pytest.raises(stages.Bad, match="no object"):
        answer(snaps, SKIP, "end:0x2FFF")


def test_copies_say_whether_they_folded_and_what_set_them_apart(snaps):
    """A folded set names its function; one apart names the element and its origin."""
    rec = answer(snaps, SMC, "fold:0x103F")
    assert [x["function"] for x in links(rec, "fold")] == ["f1"]
    assert "folded as f1" in links(rec, "fold")[0]["text"]
    assert answer(snaps, SMC, "f1")["chain"][0]["copies"] == [0x103F, 0x107B, 0x10B7]
    rec = answer(snaps, SKIP, f"fold:{BLOCK}")
    apart = links(rec, "fold")
    assert apart and not any(x["folded"] for x in apart)
    assert all(x["why"].startswith("faults") for x in apart)
    block = [f for f in links(rec, "fact") if f["role"] == "copy $1051"]
    assert {f["origin"] for f in block} == {"synthetic"}
    assert rec["origin"] == "song"
    sides = [f for f in links(answer(snaps, SMC, "fold:0x103D"), "fact") if "side" in f]
    assert sides[0]["text"].startswith("copy $103D side $1041->$1043 unreachable")
    with pytest.raises(stages.Bad, match="no set of copies"):
        answer(snaps, SKIP, "fold:1")


class Sources:
    """A stand-in for deity_informant_evidence's ``factsources.Sources``: the store of the
    skipped block
    by one synthetic run and left out, every other element by song state 0."""

    syn = True
    RUN = {
        "origin": "synthetic",
        "run": 3,
        "side": [BRANCH, BLOCK],
        "source": "0",
        "call": 2,
        "changed": [
            {
                "loc": FIELD,
                "mask": 0x80,
                "value": 0xFB,
                "kind": "song data",
                "stores": [{"pc": None, "origin": "none"}],
            }
        ],
    }
    SONG = {
        "origin": "song",
        "state": "0",
        "entries": [{"route": "certificate", "exact": "exact"}],
    }

    def __init__(self, got):
        if got is None:
            raise ValueError("nothing to source")

    def record(self, kind, key):
        """The store's record, or a song record."""
        mine = kind == "access" and key[0] == STORE
        return {
            "origins": [self.RUN] * 4 if mine else [self.SONG, self.RUN],
            "joined": not mine,
            "left_out": "unproven store" if mine else None,
        }

    def varied(self, addr):
        """The store and the run, for the field alone."""
        if addr != FIELD:
            return {"stores": [{"pc": None, "origin": "none"}], "runs": []}
        store = {"pc": STORE, "origin": "synthetic", "unproven": True}
        return {"stores": [store], "runs": [{"run": 3, "kind": "song data"}]}


def test_deity_informant_evidence_origins_name_the_state_and_the_run(
    snaps, monkeypatch
):
    """Where the stack has fact sources, a fact names its song state and route, or its
    synthetic run with the bytes it changed and the join's decision."""
    real = stages.has
    monkeypatch.setattr(
        stages, "has", lambda m, n=None: Sources if n == "Sources" else real(m, n)
    )
    rec = answer(snaps, SKIP, hex(FIELD))
    assert rec["needs"] == []
    by = {(f["element"]["pc"], f["element"]["store"]): f for f in links(rec, "fact")}
    assert by[(STORE, True)]["text"] == (
        "fact store $1057 of $3040: "
        + "synthetic run 3 of side $104F->$1051 from state 0 call 2, changed "
        "$3040&80=FB song data, stored by none; " * 2
        + "2 more synthetic runs; left out of the join: unproven store"
    )
    assert by[(STORE, True)]["origin"] == "synthetic"
    assert by[(0x1067, True)]["text"] == (
        "fact store $1067 of $3040: song state 0 (certificate exact); "
        "1 more synthetic runs"
    )
    assert links(rec, "varied")[0]["text"] == (
        "synth varies $3040: stores $1057 synthetic unproven; changed by run 3 as song data"
    )
    assert links(answer(snaps, SKIP, str(TABLE)), "varied") == []
    (snaps["plain"][1] / "facts.pkl").rename(snaps["plain"][1] / "kept.pkl")
    try:
        rec = answer(snaps, "plain", hex(FIELD))
    finally:
        (snaps["plain"][1] / "kept.pkl").rename(snaps["plain"][1] / "facts.pkl")
    assert rec["needs"] == [
        "deity-informant-evidence 0.1.0 facts (ValueError: nothing to source)"
    ]


def transfers(root):
    """A snapshot of a ``JSR`` at $0C49 whose low operand byte $0C4A play stores at $0C44,
    its high byte constant, and a ``BCC`` at $1951 with a patched offset whose next
    instruction $1953 a fact executes; synth's sides at both."""
    root.mkdir()
    sides = [
        [0x0C49, 0x0809, "closed", "0#5517: $0C54&FF=09"],
        [0x0C49, 0x084B, "closed", "0#5517: $0C54&FF=4B"],
        [0x0A65, 0x084B, "unread", "needs $1351, $1369"],
        [0x1951, 0x1953, "closed", "0#44: $1937&FF=00"],
    ]
    executed = [[0x0C44], [0x0C49], [0x1951], [0x1953]]
    access = [[0x0C44, 1, 0x0C4A], [0x194A, 1, 0x1952], [0x1947, 0, 0x1953]]
    dispatch = [
        {
            "pc": 0x0C49,
            "operands": [0x0C4A],
            "loads": [[0x0C41, 0x0C4F, 0x0C4F, 0x0C5F]],
            "entries": [4, 5, 6],
            "targets": [0x0820, 0x084B],
        }
    ]
    summary = {
        "song": {"executed": executed, "access": access},
        "sides": sides,
        "dispatch": dispatch,
    }
    info = {
        "jumps": {str(0x0C49): [0x0820, 0x084B]},
        "provenance": {"cells": [0x0C4A, 0x1952, 0x1953]},
    }
    because = {
        str(0x0C4A): {"class": "scalar", "kind": "smc"},
        str(0x1952): {"class": "scalar", "kind": "smc"},
    }
    ranges = [
        {"pc": 0x0C41, "store": False, "lo": 5, "hi": 15, "why": ["$0C2F compares Y"]},
        {"pc": 0x0C44, "store": True, "lo": 0, "hi": 0, "why": []},
    ]
    for name, data in (
        ("layout.json", {"ranges": ranges}),
        ("facts.json", summary),
        ("info.json", info),
        ("because.json", {"records": because}),
    ):
        (root / name).write_text(json.dumps(data), "utf-8")
    return why.Why(stages.Snapshot(root))


def test_a_patched_transfer_names_its_sides_targets_and_operand_stores(tmp_path):
    """Every side synth has at the pc, the lift's targets, and each operand byte play
    stores with its stores; an operand ends at an instruction a fact executes."""
    got = transfers(tmp_path / "snap")
    rec = got.answer("pc:0x0C49")
    assert [x["side"] for x in links(rec, "side")] == [
        [0x0C49, 0x0809],
        [0x0C49, 0x084B],
    ]
    assert links(rec, "side")[0]["text"] == (
        "side $0C49->$0809: closed, 0#5517: $0C54&FF=09"
    )
    assert links(rec, "transfer")[0]["text"] == (
        "patched transfer $0C49: lifted targets $0820 $084B"
    )
    operand = links(rec, "operand")
    assert [x["text"] for x in operand] == [
        "operand $0C4A scalar (smc): stored by $0C44"
    ]
    stores = [f for f in links(rec, "fact") if f["role"] == "operand"]
    assert [f["element"] for f in stores] == [
        {"pc": 0x0C44, "store": True, "addr": 0x0C4A}
    ]
    assert links(rec, "dispatch")[0]["text"] == (
        "dispatch $0C49: operands $0C4A from $0C4F-$0C5E at $0C41, targets $0820 $084B"
    )
    assert [x["text"] for x in links(rec, "index")] == [
        "index of $0C41: 5-15 ($0C2F compares Y); entries outside it: 4"
    ]
    table = links(got.answer("0x0C54"), "dispatch")
    assert [x["text"] for x in table] == [
        "dispatch table of $0C49: $0C54 is an entry (5) of $0C4F-$0C5E, loaded at $0C41 "
        "into operand $0C4A"
    ]
    assert (
        "outside the entries (0)" in links(got.answer("0x0C4F"), "dispatch")[0]["text"]
    )
    assert links(got.answer("0x0C5F"), "dispatch") == []
    rec = got.answer("pc:0x1951")
    assert [x["addr"] for x in links(rec, "operand")] == [0x1952]
    assert links(rec, "transfer") == [] and len(links(rec, "side")) == 1
    assert links(rec, "dispatch") == []
    rec = got.answer("pc:0x0A65")
    assert links(rec, "side")[0]["outcome"] == "unread"
    assert links(rec, "operand") == [] and links(rec, "transfer") == []


def test_a_snapshot_does_not_differ_from_itself(snaps, capsys):
    """Nothing differs at any stage and the exit status says so."""
    out = str(snaps[SKIP][1])
    assert stagediff.main([out, out]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "first none",
        *(f"{s} same" for s in stagediff.STAGES),
    ]


def test_dropping_synth_first_differs_at_the_synthetic_stage(snaps, capsys):
    """The joined facts and sides go, a deopt and other folds come, and the function's
    readability moves, joined to the deopt's pcs."""
    a, b = (stages.Snapshot(snaps[n][1]) for n in (SKIP, "plain"))
    rec = stagediff.compare(a, b)
    assert rec["first"] == "S2" and rec["stages"]["S1"] == rec["stages"]["S3"] == {}
    s2, s4, s5 = (rec["stages"][s] for s in ("S2", "S4", "S5"))
    assert [BLOCK] in s2["joined"]["executed"]["removed"]
    assert s2["joined"]["access"]["removed"] == [[BLOCK, 0, FIELD], [STORE, 1, FIELD]]
    assert {"side": [BRANCH, BLOCK], "from": "closed", "to": None} in s2["sides"]
    deopt = next(
        c
        for c in s4["constructs"]
        if c["construct"] == "deopt" and c["record"]["pcs"] == [BLOCK]
    )
    assert (deopt["from"], deopt["to"]) == (None, ["unrun", "facts"])
    fold = next(f for f in s4["folds"] if f["class"] == [BLOCK, 0x1061, 0x1071])
    assert (fold["from"], fold["to"]) == ("apart", "absent")
    assert fold["why"] == "faults: copy $1051 runs $1051, by synthetic"
    play = next(f for f in s5["functions"] if f["function"] == "cgen_play")
    assert play["entry"] == 0x103D and BLOCK in play["pcs"]
    assert play["keys"]["complexity"][0] < play["keys"]["complexity"][1]
    assert deopt in play["constructs"]
    assert stagediff.main([str(a.path), str(b.path)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == ["first S2", "S1 same", "S2 differs"]
    assert "    $1057: -store $1057 of $3040" in lines
    assert "    $104F $1051: closed -> -" in lines
    assert "    deopt trap(1) $1051: - -> unrun facts" in lines
    assert json.loads(json.dumps(rec)) == rec


def edited(snaps, tmp_path, name, edit):
    """A copy of `SKIP`'s snapshot in `tmp_path` whose JSON file `name` `edit` changed."""
    out = tmp_path / name.split(".")[0]
    shutil.copytree(snaps[SKIP][1], out)
    data = json.loads((out / name).read_text("utf-8"))
    edit(data)
    (out / name).write_text(json.dumps(data), "utf-8")
    return stages.Snapshot(out)


def test_a_certified_fact_dropped_is_the_first_difference(snaps, tmp_path, monkeypatch):
    """One access gone from the song set's facts shows at S1, by its pc;
    deity_informant_evidence's own
    diff of the pickles is used where the stack has one."""
    a = stages.Snapshot(snaps[SKIP][1])
    b = edited(snaps, tmp_path, "facts.json", lambda f: f["song"]["access"].pop(0))
    (b.path / "facts.pkl").unlink()
    gone = a.json("facts.json")["song"]["access"][0]
    rec = stagediff.compare(a, b)
    assert rec["first"] == "S1"
    assert rec["stages"]["S1"] == {"access": {"added": [], "removed": [gone]}}
    assert f"    {why.hx(gone[0])}: -" in "\n".join(stagediff.text(rec))
    real = stages.has
    given = {"edge": {"added": [(1, 2)], "removed": []}}
    monkeypatch.setattr(
        stages,
        "has",
        lambda m, n=None: (lambda x, y: given) if n == "diff" else real(m, n),
    )
    assert stagediff.song_diff(a, a) == {"edge": {"added": [[1, 2]], "removed": []}}
    assert stagediff.song_diff(a, b) == rec["stages"]["S1"]


def test_memory_and_lift_changes_are_reported_at_their_stages(snaps, tmp_path):
    """An object's end, a cell's class and a mirror at S3; a constant and a construct's
    rule at S4."""
    a = stages.Snapshot(snaps[SKIP][1])

    def shorter(layout):
        layout["objects"][0]["end"] -= 1

    b = edited(snaps, tmp_path, "layout.json", shorter)
    data = b.json("because.json")
    data["records"][str(FIELD)]["class"] = "byte"
    (b.path / "because.json").write_text(json.dumps(data), "utf-8")
    cells = b.json("cells.json")
    cells["mirrors"] = [{"pc": STORE, "load": BLOCK, "bytes": [FIELD, FIELD]}]
    (b.path / "cells.json").write_text(json.dumps(cells), "utf-8")
    rec = stagediff.compare(a, b)
    assert rec["first"] == "S3" and rec["stages"]["S3"] == {
        "objects": [
            {"start": TABLE, "from": [0x3015, "range"], "to": [0x3014, "range"]}
        ],
        "cells": [
            {"addr": FIELD, "from": ["field", "variable"], "to": ["byte", "variable"]}
        ],
        "mirrors": [{"store": [STORE, BLOCK], "from": None, "to": [FIELD, FIELD]}],
    }
    assert "    $3000: 12309 range -> 12308 range" in stagediff.text(rec)

    def archive(info):
        info["fixed"] = [CONSTANT]
        info["provenance"]["constructs"] = [
            {
                "construct": "variable",
                "addrs": [addr],
                "rule": "held",
                "from": "facts",
                "c": name,
                "pcs": [],
                "lines": [],
            }
            for addr, name in [(CONSTANT, "constant"), (VARIABLE, "counter")]
        ]

    a = edited(snaps, tmp_path, "info.json", archive)

    def relit(info):
        archive(info)
        info["fixed"].remove(CONSTANT)
        variables = {
            row["addrs"][0]: row
            for row in info["provenance"]["constructs"]
            if row["construct"] == "variable"
        }
        variables[CONSTANT]["rule"] = "cell"
        variables[VARIABLE].update(construct="check", addrs=[[CONSTANT, CONSTANT + 1]])
        del info["provenance"]["classes"]

    sub = tmp_path / "relit"
    sub.mkdir()
    c = edited(snaps, sub, "info.json", relit)
    rec = stagediff.compare(a, c)
    s4 = rec["stages"]["S4"]
    assert rec["first"] == "S4" and s4["fixed"] == [CONSTANT] and "folds" not in s4
    assert rec["needs"] == ["deity-informant 0.83.0 fold records"]
    moved = [(c["construct"], c["from"], c["to"], c["in"]) for c in s4["constructs"]]
    assert len(moved) == 3
    assert ("check", None, ["held", "facts"], "b") in moved
    assert ("variable", ["held", "facts"], ["cell", "facts"], "b") in moved
    assert ("variable", ["held", "facts"], None, "a") in moved
    said = stagediff.text(rec)
    assert "    variable constant $3020: held facts -> cell facts" in said
    assert "  constants changed: $3020" in said
    assert said[-1] == "needs deity-informant 0.83.0 fold records"


def test_function_keys_count_sites_by_class_per_function():
    """Each function's measures and its sites, the complexity site left to its measure."""
    report = {
        "complexity": {"f": 4},
        "lines": {"f": 9, "g": 2},
        "sites": [
            {"cls": "goto", "function": "f", "line": 3, "detail": ""},
            {"cls": "goto", "function": "f", "line": 5, "detail": ""},
            {"cls": "cognitive-complexity", "function": "f", "line": 1, "detail": "4"},
            {"cls": "opaque-name", "function": "", "line": 1, "detail": "v1"},
        ],
    }
    assert stagediff.function_keys(report) == {
        "f": {"complexity": 4, "lines": 9, "goto": 2},
        "g": {"lines": 2},
    }
    assert why.owner({"f1": {}, "f10": {}}, "f10_update") == "f10"
    assert why.owner({"f": {}, "f_x": {}}, "f_x_update_part") == "f_x"
    assert why.owner({"f1": {}}, "g") is None


def test_stagediff_refuses_what_it_cannot_compare(snaps, tmp_path, monkeypatch, capsys):
    """A directory that is no snapshot, and C that differs with no census to measure it."""
    out = str(snaps[SKIP][1])
    assert stagediff.main([out, str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("stagediff.py: ")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert stagediff.main([out, str(snaps["plain"][1])]) == 2
    assert "c-clearly is not installed" in capsys.readouterr().err


def test_lifted_keeps_what_ask_reads(snaps, tmp_path):
    """The stack of one lift answers ask's questions and pickles as ask's snapshot does."""
    stack = stages.Lifted(snaps[VFLAG][0], tmp_path / "info.json")
    assert stack.song.executed and stack.synthesized[0].sides
    assert stack.layout is not None and stack.info["headers"]
    assert pickle.loads(pickle.dumps(stack.song)).executed == stack.song.executed
    plain = SimpleNamespace(
        song=stack.song, synthesized=(None, {}, []), held=stack.held
    )
    assert stages.facts_summary(plain)["joined"] is None


@pytest.mark.parametrize("pc", [0, 1])
def test_pc_filters_access_by_instruction_only(tmp_path, pc):
    """An access flag can equal a zero-page PC belonging to a different access."""
    got = transfers(tmp_path / "snap")
    got.constructs.append(
        {
            "construct": "variable",
            "c": "shared",
            "lines": [1],
            "pcs": [pc, STORE],
            "rule": "held",
            "from": "facts",
            "facts": [
                {"kind": "access", "pc": STORE, "store": pc, "addr": FIELD},
                {"kind": "access", "pc": pc, "store": 1 - pc, "addr": FIELD},
            ],
        }
    )
    facts = links(got.answer(f"pc:{pc}"), "fact")
    assert [f["element"]["pc"] for f in facts if f["kind"] == "access"] == [pc]


def test_deopt_explains_store_omitted_from_join(tmp_path):
    """A synthetic-only store can deopt even when its incoming edge has no evidence."""
    trap = {
        "construct": "deopt",
        "c": "trap(1)",
        "lines": [7],
        "pcs": [STORE],
        "edge": [0, STORE],
        "rule": "unrun",
        "from": "facts",
        "facts": [{"kind": "edge", "pc": 0, "to": STORE}],
    }
    (tmp_path / "info.json").write_text(
        json.dumps({"provenance": {"constructs": [trap]}}), "utf-8"
    )
    summary = {
        "synthetic": {"access": [[STORE, 1, FIELD]], "executed": [[STORE]]},
        "joined": {"executed": [[STORE]]},
        "left_out": {str(STORE): [FIELD]},
    }
    (tmp_path / "facts.json").write_text(json.dumps(summary), "utf-8")
    got = why.Why(stages.Snapshot(tmp_path))
    for query in ("trap(1)", "line:7", f"pc:{STORE}"):
        rec = got.answer(query)
        assert rec["origin"] == "synthetic"
        (store,) = [f for f in links(rec, "fact") if f["kind"] == "access"]
        assert store["element"] == {"pc": STORE, "store": True, "addr": FIELD}
        assert store["left_out"] == "unproven store" and not store["joined"]


def test_stride_traces_field_storage_and_word_use(tmp_path):
    """Layout members can be promoted, excluded, or absent from old lift metadata."""
    prov = {
        "indices": [
            {
                "function": "f1_piece",
                "parameter": 0,
                "index": "index_v1",
                "stride": 7,
                "inputs": [0, 7, 14],
                "raw": True,
            }
        ],
        "signed_words": [{"low": "V0_f02", "high": "V0_f03"}],
        "shared_views": [{"base": TABLE + 1, "anchor": TABLE, "name": "table0"}],
        "field_reasons": {str(FIELD + 1): "pointer"},
    }
    info = {
        "state": {"vars": {"V0_f02[0]": FIELD, "V0_f02[1]": FIELD + 7}},
        "provenance": prov,
    }
    for name, data in (
        (stages.INFO, info),
        (stages.CELLS, {"structs": [[[FIELD, FIELD + 7], [0, 1]]]}),
        (stages.FACTS, {"song": {"access": [[STORE, 1, FIELD + 7]]}}),
    ):
        (tmp_path / name).write_text(json.dumps(data), "utf-8")
    got = why.Why(stages.Snapshot(tmp_path))
    rec = got.answer(f"stride:{FIELD}")
    assert rec["origin"] == "song"
    assert [x["variable"] for x in links(rec, "field")] == ["V0_f02[0]", "V0_f02[1]"]
    assert links(rec, "word")[0]["high"] == "V0_f03"
    other = links(got.answer(f"stride:{FIELD+1}"), "field")
    assert other[0]["reason"] == "pointer" and other[1]["variable"] is None
    with pytest.raises(stages.Bad, match="no record field"):
        got.answer("stride:1")
    assert links(got.answer("f1_piece"), "index_parameter")[0]["inputs"] == [0, 7, 14]
    assert links(got.answer(hex(TABLE)), "view")[0]["base"] == TABLE + 1
    (tmp_path / stages.INFO).write_text("{}", "utf-8")
    old = stages.Snapshot(tmp_path)
    change = stagediff.compare(old, got.snap)
    assert change["first"] == "S4"
    assert change["stages"]["S4"]["indices"]["to"] == prov["indices"]
    assert "  signed_words: 0 -> 1 records" in stagediff.text(change)


@pytest.mark.parametrize("last,stride", [(120, 10), (123, None)])
def test_song_bases(tmp_path, last, stride):
    """Exclude stores, variable displacements and partial matches."""
    reads = [
        [pc, int(pc == 4), 2, b, pc] for pc in range(1, 5) for b in (100, 110, last)
    ]
    reads.extend([[3, 0, 2, 100, 0], [5, 0, 2, 100, 5], [5, 0, 2, 110, 5]])
    (tmp_path / stages.FACTS).write_text(json.dumps({"song": {"base": reads}}), "utf-8")
    (tmp_path / stages.INFO).write_text("{}", "utf-8")
    got = why.Why(stages.Snapshot(tmp_path))
    (group,) = links(got.answer("pc:1"), "base_group")
    assert group["bases"] == [100, 110, last] and group["stride"] == stride
    assert group["reads"] == [(1, 1, 2), (2, 2, 2)]
    assert not links(got.answer("pc:3"), "base_group")


def test_split_helper_line(tmp_path):
    """A split helper has its parent's scope without attributing any exact PCs."""
    info = {"provenance": {"functions": {"f1": {"entry": 4096}}, "constructs": []}}
    (tmp_path / stages.INFO).write_text(json.dumps(info), "utf-8")
    (tmp_path / stages.C).write_text(
        "static void f1_update_5(void) {\n  return;\n}\n", "utf-8"
    )
    got = why.Why(stages.Snapshot(tmp_path))
    rec = got.answer("line:2")
    assert links(rec, "function") == links(got.answer("name:f1_update_5"), "function")
    assert links(rec, "function")[0]["function"] == "f1"
    assert rec["origin"] == "none" and rec["needs"] == [stages.FACTS]


def test_range_evidence(tmp_path):
    """A missed base, interleaved lanes and a dispatch entry have distinct evidence."""
    path = tmp_path / "dispatch"
    transfers(path)
    facts = path / stages.FACTS
    report = json.loads(facts.read_text("utf-8"))
    report["song"]["access"].extend([[0xC41, 0, 0xC54], [0xC41, 0, 0xC55]])
    facts.write_text(json.dumps(report), "utf-8")
    got = why.Why(stages.Snapshot(path))
    assert got.answer("addr:0xc50")["origin"] == "none"
    rec = got.answer("range:0xc50:0xc56:2")
    assert rec["origin"] == "song"
    (row,) = links(rec, "access_range")
    assert row["addresses"] == [0xC54] and row["dispatch"][0]["used"]
    assert len(links(got.answer("range:0xc54:0xc56"), "fact")) == 2
    for query in ("range:3:0", "range:0:65537", "range:a:4", "range:0:4:0"):
        with pytest.raises(stages.Bad):
            got.answer(query)


def test_portable_source_map_and_allocation(tmp_path):
    """A generated counter's write and state are backed by the certified execution."""
    from pypsid import write_psid  # pylint: disable=import-outside-toplevel

    data = write_psid(
        load=0x1000,
        init=0x1000,
        play=0x1006,
        image=bytes.fromhex("a9058d0020 60 ad0020 8d00d4 ee0020 60"),
    )
    stages.snapshot(data, tmp_path)
    snap = stages.Snapshot(tmp_path)
    line = next(
        i
        for i, s in enumerate(snap.text(stages.C).splitlines(), 1)
        if "io_write(SID_V_FREQ_LO0," in s
    )
    record = why.Why(snap).answer(f"line:{line}")
    assert record["origin"] == "song" and not record["needs"]
    assert links(record, "source_map")[0]["pcs"] == [0x1009]
    name = next(
        n for n, span in snap.info["memory"].items() if span == [0x2000, 0x2000]
    )
    storage = why.Why(snap).answer(f"name:{name}")
    assert storage["origin"] == "song"
    assert {(r["pc"], r["store"]) for r in links(storage, "access_range")} == {
        (0x1006, False),
        (0x100C, False),
        (0x100C, True),
    }
