"""The hand and generated C translations against the original, per SID write and play call."""

import pytest
from pysidtracker.reglog import first_divergence

from incoherent_support import BUILD, FIX, SID, VARIANTS, build_prg, gen_prg
import gen_incoherent
from sidlifter import sidtrace
from sidlifter.sidtrace import patched
from sidlifter import tunetest

PRG = BUILD / "incoherent.prg"
PRGS = {"hand": PRG, "generated": BUILD / "gen.prg"}
BUILDERS = {"hand": build_prg, "generated": gen_prg}
SONG_POS = range(0x0C66, 0x0C7B, 7)
PATT_LO, PATT_HI = 0x0D95, 0x0E0F
VARIANT_FRAMES = 6000


def test_song_identical(psid, capsys):
    """Every SID write matches the original over the HVSC song length."""
    assert sidtrace.main([str(SID), str(PRG), "--hvsc", str(FIX)]) == 0
    calls = sidtrace.song_calls(psid, 0, FIX)
    assert f"OK: {calls} frames" in capsys.readouterr().out


@pytest.fixture(scope="module", name="loop_trace")
def fixture_loop_trace(psid):
    """Reference writes over two song lengths including order list jumps."""
    frames = 2 * sidtrace.song_calls(psid, 0, FIX)
    last, out = {}, []

    def on_watch(frame, addr, value):
        if frame and value < last.get(addr, 0):
            out.append(frame)
        last[addr] = value

    trace = sidtrace.trace_psid(psid, frames, SONG_POS, on_watch)
    assert out and out[0] > frames // 2
    assert len(trace) == frames + 1
    return trace


@pytest.mark.xdist_group("incoherent-loop")
@pytest.mark.parametrize("kind", PRGS)
def test_loop_identical(kind, loop_trace):
    """Every SID write matches over twice the song length, through order list jumps."""
    got = sidtrace.trace_prg(PRGS[kind], len(loop_trace) - 1)
    assert len(got) == len(loop_trace)
    assert first_divergence(loop_trace, got) is None


def test_without_init_identical(psid):
    """A song number with bit 7 set skips init: play runs on the image's state."""
    ref = sidtrace.trace_psid(psid, VARIANT_FRAMES, song=0x80)
    assert first_divergence(ref, sidtrace.trace_psid(psid, VARIANT_FRAMES)) is not None
    got = sidtrace.trace_prg(PRG, VARIANT_FRAMES, song=0x80)
    assert first_divergence(ref, got) is None


def test_outside_data_traps(psid, tmp_path):
    """A read outside the data the hand C holds traps: every pattern pointer at the image's
    end."""
    load, _, _, image = sidtrace.psid_parts(psid)
    end, n = load + len(image), PATT_HI - PATT_LO
    patches = {PATT_LO + i: end & 0xFF for i in range(n)}
    variant = patched(psid, patches | {PATT_HI + i: end >> 8 for i in range(n)})
    tunetest.assert_traps(1, build_prg(variant, tmp_path), VARIANT_FRAMES)


@pytest.fixture(scope="module", name="reference")
def fixture_reference(request, psid):
    """Trace each patch once for both player implementations."""
    patches, unchanged = VARIANTS[request.param]
    variant = patched(psid, patches)
    ref = sidtrace.trace_psid(variant, VARIANT_FRAMES)
    same = first_divergence(ref, sidtrace.trace_psid(psid, VARIANT_FRAMES)) is None
    assert same == unchanged
    return variant, ref


@pytest.mark.parametrize(
    "reference,kind",
    tunetest.variant_params(__name__, VARIANTS, lambda _: BUILDERS),
    indirect=["reference"],
    scope="module",
)
def test_variant_identical(reference, kind, tmp_path):
    """Patched songs exercise paths the tune does not use."""
    variant, ref = reference
    got = sidtrace.trace_prg(BUILDERS[kind](variant, tmp_path), VARIANT_FRAMES)
    assert len(got) == len(ref)
    assert first_divergence(ref, got) is None


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_variant_in_song_set(name, psid, tmp_path):
    """A patched song lifted in one song set with the original plays as it does from the one
    .c with its own .h: song data is only in the .h."""
    tunetest.assert_patched_in_set(psid, VARIANTS[name][0], tmp_path, VARIANT_FRAMES)


def test_data_footprint(psid):
    """The hand C holds only the original's data, and every byte the original reads as data
    but its operand state and the state and switch it names, through order list jumps and
    over the patched variants."""
    calls = 2 * sidtrace.song_calls(psid, 0, FIX)
    patches = [p for p, _ in VARIANTS.values()]
    tunetest.assert_footprint(gen_incoherent, psid, calls, patches, VARIANT_FRAMES)


def test_mismatch_reported(psid, capsys):
    """A differing song is reported as a mismatch."""
    path = BUILD / "variant.sid"
    path.write_bytes(patched(psid, VARIANTS["speed_entry_zero"][0]))
    assert sidtrace.main([str(path), str(PRG), "--frames", str(VARIANT_FRAMES)]) == 1
    assert "MISMATCH" in capsys.readouterr().out
