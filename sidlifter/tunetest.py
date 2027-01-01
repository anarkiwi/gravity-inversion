"""Checks the tunes' tests share: generated header values, traps of the hand C, its data
footprint and the generated C of patched songs."""

from pathlib import Path

import pytest

from pysidtracker.reglog import first_divergence

from sidlifter import (
    csyntax,
    footprint,
    sidtrace,
    transliterate,
)


def variant_params(module, variants, builders):
    """Keep consumers of one module-scoped variant together under xdist."""
    return [
        pytest.param(name, kind, marks=pytest.mark.xdist_group(f"{module}-{name}"))
        for name in sorted(variants)
        for kind in builders(name)
    ]


def define(header, name):
    """The value of macro `name` in generated header text."""
    return csyntax.defines(header)[name]


def initializers(text):
    """The text of each innermost ``{...}`` list of an initializer."""
    return [part.rpartition("{")[2] for part in text.split("}") if "{" in part]


def array(header, name):
    """The bytes of initializer-list macro `name` in generated header text."""
    return bytes(csyntax.literals(define(header, name)))


def assert_traps(code, prg, *args, **kwargs):
    """`sidtrace.trace_prg(prg, *args, **kwargs)` jams at a trap whose code is `code`."""
    with pytest.raises(AssertionError) as stopped:
        sidtrace.trace_prg(prg, *args, **kwargs)
    message = str(stopped.value)
    assert " jam at $" in message and message.endswith(f" (trap {code})"), message


def song_runs(psid, calls, variants, variant_calls):
    """`footprint.Original` runs of song 0: `psid` for `calls` play calls, then each PSID of
    `variants` for `variant_calls`."""
    return [(psid, [calls], [0])] + [(v, [variant_calls], [0]) for v in variants]


def assert_clean(gen, runs, *labels, jobs=1):
    """The hand C of data generator `gen` holds only the original's data over `runs`
    (`footprint.Original`), generated from the first run's PSID with `labels`."""
    psid = runs[0][0]
    held, named = gen.held(psid, *labels), gen.named(psid, *labels)
    orig = footprint.Original(runs, jobs)
    assert footprint.check(orig, held, named) == footprint.CLEAN


def write_c(directory, text):
    """The path of ``gen.c`` written in `directory` with `text`, an empty ``gen.h`` beside it."""
    c = directory / "gen.c"
    c.write_text(text, encoding="ascii")
    c.with_suffix(".h").write_text("", encoding="ascii")
    return c


def assert_footprint(gen, psid, calls, patches, variant_calls):
    """:func:`assert_clean` of `gen` over song 0 of `psid` for `calls` play calls and of each
    `psid` patched by one of `patches` (``sidtrace.patched``) for `variant_calls`."""
    variants = [sidtrace.patched(psid, p) for p in patches]
    assert_clean(gen, song_runs(psid, calls, variants, variant_calls))


def assert_patched_in_set(psid, patches, out_dir, frames):
    """:func:`assert_variant_in_set` of `psid` patched by `patches` (``sidtrace.patched``)."""
    assert_variant_in_set(psid, sidtrace.patched(psid, patches), out_dir, frames)


def assert_variant_in_set(psid, variant, out_dir, frames, song=None):
    """`variant`, a PSID of `psid`'s player with other song data, lifted in one song set with
    `psid` (`transliterate.transliterate`'s `variants`): one .c with a header per song of
    either, and the .c with the variant's 0-based `song` header (default its start song)
    plays as the variant does for `frames` play calls."""
    song = sidtrace.default_song(variant) if song is None else song
    prg = transliterate.build(psid, out_dir, song=(0, song), variants=[variant])[0]
    ref = sidtrace.trace_psid(variant, frames, song=song)
    got = sidtrace.trace_prg(
        prg, frames, song, sid_model=sidtrace.header_model(variant)
    )
    assert first_divergence(ref, got) is None


def fake_tune(root):
    """Tune directory ``root``/tunes/t of an empty PSID whose Makefile includes common.mk
    from ``root`` with the generated translation (``GEN := 1``)."""
    tools = root / "sidlifter"
    tools.mkdir(exist_ok=True)
    for source in Path(__file__).parent.glob("*.py"):
        (tools / source.name).touch()
    docs = root / "fixtures" / "DOCUMENTS"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "Songlengths.md5").write_text("[Database]\n", encoding="ascii")
    tune = root / "tunes" / "t"
    tune.mkdir(parents=True)
    (tune / "t.sid").write_bytes(b"")
    (tune / "Makefile").write_text(
        "PSID = t.sid\nGEN := 1\ninclude ../../common.mk\n", encoding="ascii"
    )
    return tune
