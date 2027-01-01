"""Fixtures for the shared tools: the assembled Commando reference as a sample PSID, and the
real C64 ROMs."""

import os
import pathlib
import socket
from urllib.parse import urlparse

import pytest
from vagrant_moses import roms
from sidlifter.c64host import host

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def sample_psid():
    """A real PSID built by `make` (tunes/commando)."""
    return (ROOT / "tunes" / "commando" / "build" / "ref.sid").read_bytes()


@pytest.fixture(scope="session", name="real")
def fixture_real():
    """The verified real ROMs by base; skips only when their mirror is unreachable."""
    try:
        if roms.poweron_writes() is None:
            raise roms.RomFetchError("poweron: unavailable")
        return host.real_roms()
    except roms.RomFetchError as e:
        mirror = os.environ.get("C64_ROM_MIRROR", roms.DEFAULT_ROM_MIRROR)
        try:
            socket.getaddrinfo(urlparse(mirror).hostname, 443)
        except OSError:
            pytest.skip(f"real ROMs unavailable offline ({e})")
        raise


@pytest.fixture(scope="session", name="translation")
def fixture_translation(request, tmp_path_factory):
    """One read-only generated translation per tune for header, construct and census tests."""
    from sidlifter import residue  # pylint: disable=import-outside-toplevel

    name = request.param
    psid, _, _ = residue.target(name)
    return name, residue.generate(psid, tmp_path_factory.mktemp(name))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """Keep all indirect uses of the assembled sample in the offline suite."""
    for item in items:
        if "sample_psid" in item.fixturenames:
            item.add_marker(pytest.mark.local_library)
