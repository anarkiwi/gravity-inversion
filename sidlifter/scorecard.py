"""Score certified flat PSID lifts with DI's checked C replay."""

import hashlib

from deity_informant.smc import exercise, scorecard
from pypsid import PSID_MAGIC, SidFile
from retrochipmap import machine

C64 = machine("c64").with_labels("ram", "vectors")


def psid(path, row):
    """Check a frozen input and replay the manifest song for its requested duration."""
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise ValueError("input digest changed")
    sid = SidFile.parse(data)
    row["songs"] = sid.header.songs
    image, init, play, loaded, profile = psid_image(sid, row["song"])
    return exercise.program(
        image,
        init,
        play,
        loaded,
        row["plays"],
        initial=row["song"] - 1,
        volatile=profile.volatile,
        devices=profile.model,
        score=True,
    )


def psid_image(sid, song):
    """Validate a one-based song and place its image and SID banks in the C64 address space."""
    h = sid.header
    start = sid.load_address
    end = start + len(sid.image)
    if (
        h.magic != PSID_MAGIC
        or not h.play_address
        or end > 65536
        or not 1 <= song <= h.songs
    ):
        raise ValueError("expected flat PSID with explicit play entry and valid song")
    image = bytearray(65536)
    image[start:end] = sid.image
    profile = C64.with_banks("SID", h.sid_addresses[1:]).spaces["memory"]
    return image, h.init_address or start, h.play_address, (start, end), profile


def main(argv=None):
    """Run a manifest or summarize existing measurements."""
    return scorecard.main(argv, manifest=psid)


if __name__ == "__main__":
    raise SystemExit(main())
