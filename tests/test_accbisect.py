"""Tests for sidlifter/accbisect.py: the fewest certified access sites whose use breaks a lift."""

from sidlifter import accbisect


def test_fewest_finds_the_one_site_whose_leaving_out_matches():
    """Halving the sites keeps the half whose leaving out matches, down to the one."""
    sites = [(pc, False) for pc in range(0x1000, 0x1010)]
    bad = (0x100A, False)
    seen = []

    def differs(left_out):
        seen.append(len(left_out))
        return bad not in left_out

    assert accbisect.fewest(sites, differs) == [bad]
    assert seen == [8, 8, 4, 2, 2, 1]


def test_fewest_stops_where_neither_half_alone_matches():
    """Two sites each breaking the lift alone: no half matches, so the whole is the answer."""
    sites = [(1, False), (2, True), (3, False), (4, True)]

    def differs(left_out):
        return not {(1, False), (4, True)} <= left_out

    assert accbisect.fewest(sites, differs) == sites
