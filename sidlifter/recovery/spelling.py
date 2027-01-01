"""How the recovery passes spell the names they give."""

import string

from sidlifter.csyntax import addressed, numbered

PREFIXES = ("voice_", "stored_", "saved_")
WORDS = ("frequency", "pulse_width")
#: The low byte or bits of a voice's word, or of its saved copy, by the word's name.
ADJUSTED = {
    f"{prefix}_{word}_{part}": word
    for prefix in ("voice", "saved")
    for word in WORDS
    for part in ("lo", "bits")
}


def unnumbered(name):
    """A name without the number that tells it from another of its spelling."""
    stem, _, number = name.rpartition("_")
    return stem if stem and number.isdecimal() else name


def unprefixed(name, prefixes=PREFIXES):
    """A name without the first of the prefixes it has."""
    return name.removeprefix(next(filter(name.startswith, prefixes), ""))


def member(name):
    """The layout, member and number a recovered column names: ``rows1_value2``."""
    layout, _, rest = name.partition("_")
    kind = rest.rstrip(string.digits)
    if not kind or not numbered(layout, "rows", "stream"):
        return None
    return layout, kind, rest[len(kind) :]


def spellings(name):
    """What a recovered name may be without its prefix: itself, then without `_bits`, its
    number or both."""
    name = unprefixed(name)
    plain = unnumbered(name)
    return name, name.removesuffix("_bits"), plain, plain.removesuffix("_bits")


def recovered(name, roles):
    """The one of the roles a name spells, under a prefix, `_bits` or a number."""
    return next(filter(roles.__contains__, spellings(name)), None)


def position(name):
    """The numbered position of a stream or table a name spells, None of other names."""
    for spelled in spellings(name):
        if (member(unnumbered(spelled)) or ("", ""))[1:] == ("pos", ""):
            return spelled
    return None


def lane_array(name):
    """Whether the lifter names an instance's field so: ``V0_f13``."""
    return addressed(name, "V")


def stream_position(name):
    """Whether a name is a stream's position: ``stream1_pos``."""
    layout = name.removesuffix("_pos")
    return layout != name and layout.rstrip(string.digits) == "stream"


def record_reader(name):
    """Whether a name is a held span's record reader: ``c0_record``."""
    return name.endswith("_record") and numbered(name.removesuffix("_record"), "c")
