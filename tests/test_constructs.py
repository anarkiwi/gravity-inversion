"""The construct maps (tunes/*/constructs.json) against the originals and the generated C:
each entry valid and covered as the map says, and translated as the hand C does (cgen's
provenance)."""

import functools

import pytest
from deity_informant import runfacts
from vagrant_moses.cgen import VOLATILE

from sidtrace import default_song, psid_parts
from transliterate import song_states, transliterate
import constructs

TUNES = ("commando", "incoherent", "automatas", "ghouls", "emomyst")
UNCHECKED = {"region", "inline_repeat", "unrolled_stores", "per_voice_paths"}
MISSED = {}


@functools.cache
def checked(tune):
    """constructs.check of the tune's map."""
    return constructs.check(tune, 4)


@functools.cache
def provenance(tune):
    """cgen's provenance of the tune's generated C, with the instructions the C translates
    (`starts`), the addresses of its promoted variables (`vars`) and those its reads and
    pointer sets reach (`reads`, from play's certified facts from the start song's state).
    """
    m = constructs.load(tune)
    psid = (constructs.ROOT / m["psid"]).read_bytes()
    _, _, info = transliterate(psid, "t.h")
    state = song_states(psid, [default_song(psid)])[0]
    facts = runfacts.certify([state.memory], psid_parts(psid)[2], VOLATILE)
    reads = {
        int(a)
        for (pc, store), addrs in facts.accesses.items()
        if not store and pc in info["starts"]
        for a in addrs
    }
    return {
        **info["provenance"],
        "starts": set(info["starts"]),
        "vars": set(info["state"]["vars"].values()),
        "reads": reads | {int(a) for w in info["ptr_sets"].values() for a in w},
    }


def _entries():
    keys = [
        f"{t}:{c['id']}"
        for t in TUNES
        for c in constructs.load(t)["constructs"]
        if c["kind"] not in UNCHECKED
    ]
    return [
        pytest.param(
            *k.split(":"),
            marks=(
                [pytest.mark.xfail(strict=True, reason=MISSED[k])]
                if k in MISSED
                else []
            ),
            id=k,
        )
        for k in keys
    ]


def _calls(prov, target):
    return {
        tuple(call)
        for f in prov["functions"].values()
        if f["entry"] == target
        for call in f["calls"]
    }


def lifted(c, prov):  # pylint: disable=too-many-return-statements
    """True if the generated C has the construct in the form the hand C gives it."""
    k, gotos = c["kind"], {tuple(e) for e in prov["gotos"]}
    if k == "loop":
        return c["head"] in prov["loops"]
    if k == "multi_entry_loop":
        return c["head"] in prov["loops"] and not {tuple(e) for e in c["edges"]} & gotos
    if k in ("call", "fall_call", "tail_call"):
        shared = {j for j, _ in c.get("shared", [])}
        sites = c.get("sites", []) + c.get("falls", []) + c.get("jumps", [])
        calls = {s for s, t in _calls(prov, c["target"]) if t == c["target"]}
        return set(sites) - shared <= calls and not shared & calls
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
        # An edge from code the C does not translate leaves no goto; one the structuring
        # left a goto may be reduced to a call of a tail or a return.
        gone = all(e[0] not in prov["starts"] for e in c["edges"])
        placed = gotos | {tuple(e) for e in prov.get("reduced", ())}
        return gone or {tuple(e) for e in c["edges"]} <= placed
    if k == "join":
        return not {tuple(e) for e in c["edges"]} & gotos
    if k == "short_circuit":
        return any(set(c["branches"]) <= set(ch) for ch in prov["conditions"])
    if k == "switch":
        edges = {tuple(e) for e in c.get("edges", [])}
        return c["dispatch"] in prov["switches"] and not edges & gotos
    return all(tuple(e) in gotos or _calls(prov, e[1]) for e in c["edges"])


@pytest.mark.slow
@pytest.mark.parametrize("tune", TUNES)
def test_map(tune):
    """Every entry is valid in the original's listing and covered as the map says."""
    m = {c["id"]: c for c in constructs.load(tune)["constructs"]}
    for cid, (errors, covered, _) in checked(tune).items():
        assert not errors, (cid, errors)
        assert covered == m[cid].get("covered", True), cid


@pytest.mark.slow
@pytest.mark.parametrize("tune,cid", _entries())
def test_lifted(tune, cid):
    """The generated C has the construct in the hand C's form."""
    c = next(c for c in constructs.load(tune)["constructs"] if c["id"] == cid)
    assert lifted(c, provenance(tune)), c["hand"]


def test_main(capsys):
    """The CLI validates a map and prints each entry, with what the original's run covers."""
    assert constructs.main(["commando", "--jobs", "2"]) == 0
    out = capsys.readouterr().out
    assert "commando:drum-condition: ok (covered)" in out
    assert "commando:skydive-condition: ok (not covered)" in out
