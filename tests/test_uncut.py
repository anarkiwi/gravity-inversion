"""deity-informant's lift of each curated tune from play's certified run facts alone against
its lift that also discovers the program without them (``transliterate``'s ``uncut``): one
.c. A tune with code no run reaches differs until synthetic facts run every path."""

import pytest

import transliterate
from constructs import ROOT, load

#: Tunes whose run facts alone leave copies of a routine unrun: ``tune: why``.
UNRUN = {
    "ghouls": "its voices' copies ran only in part, so they fold only with the uncut discovery",
    "incoherent": "a tail its unrun arms share is a function of its own over the cut code",
    "emomyst": "code past the run facts' cut is constant code only with the uncut discovery",
}


@pytest.mark.parametrize(
    "tune",
    [
        (
            pytest.param(t, marks=pytest.mark.xfail(strict=True, reason=UNRUN[t]))
            if t in UNRUN
            else t
        )
        for t in ("commando", "automatas", "ghouls", "incoherent", "emomyst")
    ],
)
def test_cut_lift_is_the_uncut_lift(tune):
    """The .c lifted from the run facts alone is the .c with the uncut discovery."""
    psid = (ROOT / load(tune)["psid"]).read_bytes()
    cut = transliterate.transliterate(psid, "gen.h", uncut=False)[0]
    assert cut == transliterate.transliterate(psid, "gen.h", uncut=True)[0]
