"""Offline resolution of pinned releases."""

import pytest
from fixturecache import Entry, Manifest, MissingFixture

from sidlifter import gtfixture


def test_local_release(monkeypatch, tmp_path):
    """A corrupt archive cannot mask a verified backup or poison the cache."""
    monkeypatch.setattr(gtfixture, "ROOT", tmp_path)
    monkeypatch.setenv("FIXTURECACHE_DIR", str(tmp_path / "objects"))
    monkeypatch.setenv("FIXTURECACHE_OFFLINE", "1")
    monkeypatch.delenv("FIXTURECACHE_SOURCES", raising=False)
    legacy = tmp_path / "fixtures" / "release.zip"
    legacy.parent.mkdir()
    legacy.write_bytes(b"release")
    Manifest(gt2=Entry.from_file(legacy)).save(tmp_path / "fixtures.toml")
    legacy.write_bytes(b"incomplete")
    with pytest.raises(MissingFixture):
        gtfixture.release()
    backup = tmp_path / "backup"
    backup.mkdir()
    (backup / "renamed").write_bytes(b"release")
    monkeypatch.setenv("FIXTURECACHE_SOURCES", str(backup))
    assert gtfixture.release().read_bytes() == b"release"
    monkeypatch.delenv("FIXTURECACHE_SOURCES")
    assert gtfixture.release().read_bytes() == b"release"
    monkeypatch.setenv("FIXTURECACHE_DIR", str(tmp_path / "new"))
    legacy.write_bytes(b"release")
    assert gtfixture.release().read_bytes() == b"release"
