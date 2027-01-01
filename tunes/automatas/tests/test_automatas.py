"""The hand and generated C translations against the original, per SID write and play call."""

import functools

import pytest
from pypsid import parse_sid_header
from pysidtracker.reglog import first_divergence

from automatas_support import BUILD, FIX, SID, build_prg, gen_prg
from vagrant_moses.memmap import PAL

import gen_automatas
from sidlifter import (
    sidtrace,
    tunetest,
)
from sidlifter.transliterate import transliterate

ARRANGER_POS = range(0x10EB, 0x10EC)
VARIANT_CALLS = 30000
PAT_LO, PAT_HI = 0x1A00, 0x1A80
PRGS = {"hand": BUILD / "automatas.prg", "generated": BUILD / "gen.prg"}
BUILDERS = {"hand": build_prg, "generated": gen_prg}


@pytest.fixture(scope="module", name="loop_trace")
def fixture_loop_trace(psid):
    """Reference writes through the second arranger wrap and its tail."""
    pos = []
    trace = sidtrace.trace_psid(
        psid, 300_000, ARRANGER_POS, lambda f, _, v: pos.append((f, v))
    )
    wraps = [f for (_, a), (f, b) in zip(pos, pos[1:]) if b <= a]
    calls = wraps[1] + 1000
    assert len(trace) > calls
    return trace[: calls + 1]


def test_cia_rate(psid):
    """The HVSC length (5:23) spans play calls at the CIA 1 timer A period init sets."""
    assert sidtrace.song_calls(psid, 0, FIX) == int(323 * PAL.clock_hz / 0x999)


def test_song_identical(capsys):
    """Every SID write matches the original over the HVSC song length."""
    args = [str(SID), str(BUILD / "automatas.prg")]
    assert sidtrace.main(args + ["--hvsc", str(FIX)]) == 0
    assert "OK: 129521 frames" in capsys.readouterr().out


@pytest.mark.xdist_group("automatas-loop")
@pytest.mark.parametrize("kind", PRGS)
def test_loop_identical(kind, loop_trace):
    """Every SID write matches through the arranger loop, played twice."""
    got = sidtrace.trace_prg(PRGS[kind], len(loop_trace) - 1, sid_model=MODEL)
    assert len(got) == len(loop_trace)
    assert first_divergence(loop_trace, got) is None


MODEL = sidtrace.header_model(SID.read_bytes())
VARIANTS = {
    "semitone_route": ({0x2CC9: 0x05, 0x2CCC: 0x70}, {}),
    "semitone_high": ({0x2CC9: 0x7F, 0x2D84: 0x6A}, {}),
    "detune_carry": ({0x1081: 0xF0}, {}),
    "sid6581": ({}, {"sid_model": "6581"}),
}


@pytest.fixture(scope="module", name="reference")
def fixture_reference(request, psid):
    """Reference playback and chip selection for a patched song."""
    patches, machine = VARIANTS[request.param]
    machine = {"sid_model": MODEL} | machine
    variant = sidtrace.patched(psid, patches)
    ref = sidtrace.trace_psid(variant, VARIANT_CALLS, **machine)
    assert first_divergence(ref, sidtrace.trace_psid(psid, VARIANT_CALLS)) is not None
    return variant, ref, machine


def _builders(name):
    """The model probe covers generated playback on the alternate chip."""
    return ("hand",) if VARIANTS[name][1] else BUILDERS


@pytest.mark.parametrize(
    "reference,kind",
    tunetest.variant_params(__name__, VARIANTS, _builders),
    indirect=["reference"],
    scope="module",
)
def test_variant_identical(reference, kind, tmp_path):
    """Patched songs and an alternate chip exercise paths the tune does not use."""
    variant, ref, machine = reference
    prg = BUILDERS[kind](variant, tmp_path)
    got = sidtrace.trace_prg(prg, VARIANT_CALLS, **machine)
    assert len(got) == len(ref)
    assert first_divergence(ref, got) is None


MACHINES = {m: {"sid_model": m} for m in ("6581", "8580")}


def _on_chip(psid, model):
    """`psid` with its header naming SID `model` alone."""
    head = parse_sid_header(psid)
    flags = head.flags & ~0x30 | sidtrace.MODEL_FLAGS[model]
    return head.replace(flags=flags).to_bytes() + psid[head.data_offset :]


@functools.cache
def _lift(psid):
    """One translation per distinct PSID header and body."""
    return transliterate(psid, "gen.h")[:2]


@pytest.mark.xdist_group("automatas-chip")
@pytest.mark.parametrize("model", sorted(MACHINES))
def test_generated_model_probe(model, psid, tmp_path):
    """Init's SID model probe is answered once at lift time on the header's chip: the tune's
    lift is its header chip's, the chips' lifts and plays differ, and the C lifted on each
    chip plays as the original does on that chip."""
    chip = _on_chip(psid, model)
    assert sidtrace.header_model(chip) == model
    assert (_lift(psid) == _lift(chip)) == (model == MODEL)
    ref = sidtrace.trace_psid(psid, VARIANT_CALLS, **MACHINES[model])
    for other in set(MACHINES) - {model}:
        alt = sidtrace.trace_psid(psid, VARIANT_CALLS, **MACHINES[other])
        assert first_divergence(ref, alt) is not None
        assert _lift(chip) != _lift(_on_chip(psid, other))
    got = sidtrace.trace_prg(gen_prg(chip, tmp_path), VARIANT_CALLS, **MACHINES[model])
    assert first_divergence(ref, got) is None


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_variant_in_song_set(name, psid, tmp_path):
    """A patched song lifted in one song set with the original plays as it does from the one
    .c with its own .h: song data is only in the .h."""
    tunetest.assert_patched_in_set(psid, VARIANTS[name][0], tmp_path, VARIANT_CALLS)


@pytest.mark.parametrize("where", ["code", "end"])
def test_outside_data_traps(where, psid, tmp_path):
    """A read outside the data the hand C holds traps: every pattern pointer at a code byte
    no read takes, or at the image's end."""
    load, _, _, image = sidtrace.psid_parts(psid)
    addr = {"code": max(gen_automatas.CODE_READ[:3]) + 1, "end": load + len(image)}[
        where
    ]
    patches = {PAT_LO + i: addr & 0xFF for i in range(0x80)}
    variant = sidtrace.patched(
        psid, patches | {PAT_HI + i: addr >> 8 for i in range(0x80)}
    )
    tunetest.assert_traps(1, build_prg(variant, tmp_path), VARIANT_CALLS)


def test_data_footprint(psid):
    """The hand C holds only the original's data, and every byte the original reads as data
    but its operand state and the voice state it names, over the song and the patched
    variants."""
    calls = sidtrace.song_calls(psid, 0, FIX)
    patches = [p for p, _ in VARIANTS.values() if p]
    tunetest.assert_footprint(gen_automatas, psid, calls, patches, VARIANT_CALLS)


def test_mismatch_reported(psid, capsys):
    """A differing song is reported as a mismatch."""
    variant = sidtrace.patched(psid, VARIANTS["semitone_route"][0])
    path = BUILD / "variant.sid"
    path.write_bytes(variant)
    args = [str(path), str(BUILD / "automatas.prg"), "--frames", "20000"]
    assert sidtrace.main(args) == 1
    assert "MISMATCH" in capsys.readouterr().out
