"""GoatTracker 2 songs packed with the real 6502 playroutine, and the packer's layout.

The song is packed by pygoattracker's ``pack.pack_song`` (the song data laid out as
``songimage.song_image`` lays it, greloc's order, fixed table slots, and GoatTracker 2.76's
``player.s`` assembled after it with the defines given) from the pinned release archive
(docs/gensongs.md).
"""

import functools
import io
import zipfile
from dataclasses import replace

from pygoattracker import gt2sources
from pygoattracker.model import Pattern
from pygoattracker.pack import pack_song
from pygoattracker.packed import orderlist_bytes, pattern_bytes
from pygoattracker.songimage import BASE
from pygoattracker.typed import packed_rows, raw_rows, rows_of
from pysidtracker.testing import fetch_verified

from constructs import ROOT

#: The release archive and member of the playroutine source.
SOURCE = ("gt2_276.zip", "src/player.s")
#: The instrument columns, the table columns and the pointer tables play reads.
INSTRUMENT = (
    "mt_insad",
    "mt_inssr",
    "mt_inswaveptr",
    "mt_inspulseptr",
    "mt_insfiltptr",
    "mt_insvibparam",
    "mt_insvibdelay",
    "mt_insgatetimer",
    "mt_insfirstwave",
)
TABLES = {
    "wavetable": ("mt_wavetbl", "mt_notetbl"),
    "pulsetable": ("mt_pulsetimetbl", "mt_pulsespdtbl"),
    "filtertable": ("mt_filttimetbl", "mt_filtspdtbl"),
    "speedtable": ("mt_speedlefttbl", "mt_speedrighttbl"),
}
POINTERS = (
    "mt_freqtbllo",
    "mt_freqtblhi",
    "mt_songtbllo",
    "mt_songtblhi",
    "mt_patttbllo",
    "mt_patttblhi",
)
DATA = (*INSTRUMENT, *(n for pair in TABLES.values() for n in pair), *POINTERS)


@functools.cache
def source():
    """The playroutine source parsed (`pygoattracker.gt2sources.parse`) from the pinned
    release archive (`make fixture` fetches it into fixtures/; SHA-256 checked)."""
    archive, member = SOURCE
    path, sha256 = gt2sources.ARCHIVES[archive]
    url = f"https://csdb.dk/getinternalfile.php/{path}"
    data = fetch_verified(url, sha256, cache_dir=ROOT / "fixtures", name=archive)
    with zipfile.ZipFile(io.BytesIO(data.read_bytes())) as z:
        return gt2sources.parse(z.read(member).decode("latin-1"))


def pack(song, defines=None):
    """`song` (a TypedSong) packed with the playroutine built with `defines` over the
    full-featured build's (`NOEFFECTS` packing no commands, `NOWAVEDELAY` waveforms as
    greloc packs them), as pygoattracker's ``pack.Packed``."""
    return pack_song(song, mode="spec", defines=defines, source=source(), strict=False)


def symbols(packed):
    """The assembler's symbols of `packed`: labels, relocator defines and tables."""
    return packed.found.symbols


def _span(name, address, length, **more):
    return {"name": name, "address": address, "length": length, **more}


def layout(packed):
    """JSON-ready layout of `packed`: each table play reads with its address and length,
    the orderlists and patterns, the playroutine's code range and entries."""
    song, sym = packed.song, symbols(packed)
    tables = [_span(n, sym[n], len(song.instruments)) for n in INSTRUMENT]
    for key, (left, right) in TABLES.items():
        n = len(getattr(song, key))
        tables += [_span(left, sym[left], n), _span(right, sym[right], n)]
    order = [o for s in song.subtunes for o in s.channels]
    for lo in ("mt_songtbl", "mt_patttbl"):
        n = len(order) if lo == "mt_songtbl" else len(song.patterns)
        tables += [_span(lo + half, sym[lo + half], n) for half in ("lo", "hi")]
    tables += [_span(n, sym[n], 128) for n in ("mt_freqtbllo", "mt_freqtblhi")]
    channels = len(song.subtunes[0].channels)
    lo, hi = packed.code
    fx = not packed.defines.get("NOEFFECTS")
    return {
        "load": BASE,
        "init": packed.init,
        "play": packed.play,
        "code": [lo, hi],
        "defines": packed.defines,
        "tables": tables,
        "orderlists": [
            _span(
                f"orderlist {k // channels}.{k % channels}", a, len(orderlist_bytes(o))
            )
            | {"subtune": k // channels, "channel": k % channels}
            for k, (a, o) in enumerate(zip(_pointers(packed, "mt_songtbl"), order))
        ],
        "patterns": [
            _span(f"pattern {k}", a, len(pattern_bytes(packed_pattern(p, fx))))
            for k, (a, p) in enumerate(
                zip(_pointers(packed, "mt_patttbl"), song.patterns)
            )
        ],
    }


def packed_pattern(rows, commands=True):
    """The packed rows of typed pattern `rows` as greloc packs them, without their
    commands unless `commands`."""
    rows = packed_rows(rows_of(Pattern(raw_rows(rows))))
    return rows if commands else tuple(replace(r, command=None) for r in rows)


def _pointers(packed, name):
    """The addresses the `name` lo/hi pointer table holds."""
    img, sym = packed.image, symbols(packed)
    lo, hi = sym[name + "lo"] - BASE, sym[name + "hi"] - BASE
    return [img[lo + k] | img[hi + k] << 8 for k in range(0x100)]
