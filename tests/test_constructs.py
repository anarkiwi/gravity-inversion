"""The construct maps (tunes/*/constructs.json) against the originals and the generated C:
each entry valid and covered as the map says, and translated as the hand C does (cgen's
provenance)."""

import pytest
from deity_informant_evidence import runfacts
from vagrant_moses.memmap import VOLATILE

from _lifts import case

from sidlifter import (
    constructs,
    emitmetrics,
)
from sidlifter.sidtrace import default_song, psid_parts
from sidlifter.transliterate import song_states
from sidlifter.residue import TUNES

pytestmark = pytest.mark.local_library

UNCHECKED = {"region", "inline_repeat", "unrolled_stores", "per_voice_paths"}
#: Why emomyst's shared tails past tick2 are not lifted as functions.
_UNRUN_TICK2 = (
    "JSR $1400 at $11E2 is run by no song and synth cannot reach it under its bounds; "
    "only code-only discovery (uncut, removed) found it; loosening synth (reads of "
    "song-constant bytes, stores to any byte play stores) is deferred until after the migration"
)
MISSED = {
    "emomyst:hard_restart.wf_arp": _UNRUN_TICK2,
    "emomyst:tick2.cnt_play2": _UNRUN_TICK2,
}


@pytest.fixture(scope="session", name="provenance")
def fixture_provenance(translation):
    """cgen's provenance of the tune's generated C, with the instructions the C translates
    (`starts`), the addresses it allocates for persistent writes (`vars`), those its reads
    reach (`reads`, from play's certified facts from the start song's state),
    the transfers play's certified facts over every song, joined with its synthetic facts as
    the lift joins them, take (`ran`) and the instructions they execute (`executed`), and the
    transfers the C traps at as never run (`unrun`, ``(from, to)``).
    """
    _, unit = translation
    psid, info = unit.psid, unit.info
    state = song_states(psid, [default_song(psid)])[0]
    facts = runfacts.certify([state.memory], psid_parts(psid)[2], VOLATILE)
    paths = info["paths"]
    reads = {
        int(a)
        for (pc, store), addrs in facts.accesses.items()
        if not store and pc in info["starts"]
        for a in addrs
    }
    stores = {
        int(a)
        for (pc, store), addrs in facts.accesses.items()
        if store and pc in info["starts"]
        for a in addrs
    }
    state_bytes = {a for a in stores if emitmetrics.allocated(info, a)}
    return {
        **emitmetrics.control_evidence(unit.text, info),
        "starts": set(info["starts"]),
        "vars": state_bytes,
        "cells": stores,
        "reads": reads,
        "ran": {tuple(e) for e in paths["edges"]},
        "executed": set(paths["executed"]),
        "unrun": {(t[2], t[1]) for t in info["traps"].values() if t[0] == "unrun"},
    }


def _entries():
    for tune in TUNES:
        for item in constructs.load(tune)["constructs"]:
            if item["kind"] in UNCHECKED:
                continue
            key = f"{tune}:{item['id']}"
            marks = (
                [pytest.mark.xfail(strict=True, reason=MISSED[key])]
                if key in MISSED
                else []
            )
            yield case(tune, item["id"], marks=marks, id=key)


def _calls(prov, target):
    return {
        tuple(call)
        for f in prov["functions"].values()
        if f["entry"] == target
        for call in f["calls"]
    }


def _edge_kept(e, prov):
    """Whether the C keeps transfer ``e`` of the original as the certified facts say: one
    they take from translated code is translated, as a ``goto`` or structured without one;
    one they never take is a reported trap where its source is translated, else lies in code
    the C cuts off; one they take from code the C does not translate is lost."""
    translated = e[0] in prov["starts"]
    if e in prov["ran"]:
        return translated
    return e in prov["unrun"] or not translated


def _ran(pc, prov):
    """Whether the certified facts execute the instruction at ``pc``; one they never execute
    is gone from the C, as untranslated code or behind a reported trap."""
    return pc in prov["executed"]


def _short_circuit(c, prov):
    """Whether the C keeps short circuit ``c`` as one condition of the branches the
    certified facts run; with a branch cut off at a reported trap, those that ran, and one
    branch left alone is no short circuit to keep."""
    ran = {b for b in c["branches"] if _ran(b, prov)}
    cut = ran != set(c["branches"]) and any(a in ran for a, _ in prov["unrun"])
    if cut and len(ran) < 2:
        return True
    return any(ran <= set(ch) for ch in prov["conditions"]) and (
        cut or not ran ^ set(c["branches"])
    )


def lifted(c, prov):  # pylint: disable=too-many-return-statements
    """True if the generated C has the construct in the form the hand C gives it."""
    k, gotos = c["kind"], {tuple(e) for e in prov["gotos"]}
    if k == "loop":
        back = (c["back"], c["head"])
        return (
            c["head"] in prov["loops"]
            or not _ran(back[0], prov)
            and _edge_kept(back, prov)
        )
    if k == "multi_entry_loop":
        return c["head"] in prov["loops"] and not {tuple(e) for e in c["edges"]} & gotos
    if k in ("call", "fall_call", "tail_call"):
        shared = {j for j, _ in c.get("shared", [])}
        sites = c.get("sites", []) + c.get("falls", []) + c.get("jumps", [])
        sites = {s for s in sites if _ran(s, prov)}
        calls = {s for s, t in _calls(prov, c["target"]) if t == c["target"]}
        return sites - shared <= calls and not shared & calls
    if k == "unrolled":
        return any(
            f["index"] and set(c["copies"]) <= set(f["copies"])
            for f in prov["functions"].values()
        )
    if k == "smc":
        if c["lift"] == "variable":
            return c["cell"] in prov["vars"]
        if c["lift"] == "forwarded":
            return (
                c["cell"] in prov["cells"]
                and c["cell"] not in prov["vars"]
                and c["cell"] not in prov["reads"]
            )
        if c["lift"].startswith("no variable"):
            return c["cell"] not in prov["vars"] and c["reader"] in prov["switches"]
        return c["cell"] in prov["cells"]
    if k == "goto":
        return all(_edge_kept(tuple(e), prov) for e in c["edges"])
    if k == "join":
        return not {tuple(e) for e in c["edges"]} & gotos
    if k == "short_circuit":
        return _short_circuit(c, prov)
    if k == "switch":
        edges = {tuple(e) for e in c.get("edges", [])}
        return c["dispatch"] in prov["switches"] and not edges & gotos
    return all(tuple(e) in gotos or _calls(prov, e[1]) for e in c["edges"])


@pytest.mark.slow
@pytest.mark.parametrize("tune", TUNES)
def test_map(tune):
    """Every entry is valid in the original's listing and covered as the map says."""
    m = {c["id"]: c for c in constructs.load(tune)["constructs"]}
    for cid, (errors, covered, _) in constructs.check(tune, 4).items():
        assert not errors, (cid, errors)
        assert covered == m[cid].get("covered", True), cid


@pytest.mark.slow
@pytest.mark.parametrize(
    "translation,cid", list(_entries()), indirect=["translation"], scope="session"
)
def test_lifted(translation, cid, provenance):
    """The generated C has the construct in the hand C's form."""
    tune, _ = translation
    c = next(c for c in constructs.load(tune)["constructs"] if c["id"] == cid)
    assert lifted(c, provenance), c["hand"]


def test_main(capsys):
    """The CLI validates a map and prints each entry, with what the original's run covers."""
    assert constructs.main(["commando", "--jobs", "2"]) == 0
    out = capsys.readouterr().out
    assert "commando:drum-condition: ok (covered)" in out
    assert "commando:skydive-condition: ok (not covered)" in out
