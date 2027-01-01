"""benchstates: start states as learn_bench reads them."""

import pickle

from pypsid import parse_sid_header
from jennings_handler.psid import psid_parts

from sidlifter import benchstates


def test_states_per_song_and_the_play_address(tmp_path, sample_psid):
    """One full RAM state per song, with play's address and the volatile spans."""
    psid = tmp_path / "commando.sid"
    psid.write_bytes(sample_psid)
    assert benchstates.main([str(psid), "--out", str(tmp_path / "out")]) == 0
    doc = pickle.loads((tmp_path / "out" / "commando.pkl").read_bytes())
    assert doc["play"] == psid_parts(sample_psid)[2]
    assert len(doc["states"]) == parse_sid_header(sample_psid).songs
    assert all(len(s) == 0x10000 for s in doc["states"]) and doc["volatile"]
