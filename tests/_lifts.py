"""Keep each translation and its consumers on one xdist worker."""

import pytest

from sidlifter import residue


def case(name, *args, marks=(), **kwargs):
    """Parametrize the session translation by name, preserving each check's marks."""
    if name in residue.TUNES:
        marks = (*marks, pytest.mark.local_library)
    return pytest.param(
        name, *args, marks=[pytest.mark.xdist_group(name), *marks], **kwargs
    )


TUNES = tuple(map(case, residue.TUNES))

FUZZ = tuple(case(name, id=name.removeprefix("fuzz-")) for name in residue.FUZZ)
