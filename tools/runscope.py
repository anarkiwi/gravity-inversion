"""The calls of play a tune's run facts are held over (docs/scope.md).

`length`: each song's documented length, the calls HVSC's Songlengths.md5 gives it at the
tune's cadence; `forever`: every call; a count given by the caller for a tune with no entry.
Forever is the default; a length or a count is held only when asked. A tune asked for its
length that has none falls back to forever, and says so.
"""

import dataclasses
import functools
import hashlib
import pathlib
import sys

from awhbitahl import runfacts
from pysidtracker.songlength import read_songlengths, song_calls

LENGTH, FOREVER, CALLS = "length", "forever", "calls"
MODES = (LENGTH, FOREVER)
#: The scope held where none is asked for: every call. A length is held only when asked.
DEFAULT = FOREVER
#: The HVSC root read where none is given: the fixtures `make fixture` fetches.
FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "fixtures"
#: The documented lengths' file under an HVSC root.
LISTED = pathlib.PurePath("DOCUMENTS", "Songlengths.md5")


@dataclasses.dataclass(frozen=True)
class Asked:
    """The scope a caller asks for: `mode` (`LENGTH` or `FOREVER`, None the default), or
    `calls`, one count or one per start state; `hvsc` the root whose Songlengths.md5 gives
    the documented lengths (None the fixtures)."""

    mode: str = None
    calls: object = None
    hvsc: object = None


@dataclasses.dataclass(frozen=True)
class Held:
    """The scope a run held: `mode` (`LENGTH`, `FOREVER` or `CALLS`), the `calls` of each
    start state (None: every call) and `why` in a few words."""

    mode: str
    calls: tuple = None
    why: str = ""

    def json(self):
        """The JSON-ready record."""
        calls = None if self.calls is None else list(self.calls)
        return {"mode": self.mode, "calls": calls, "why": self.why}

    def over(self, calls):
        """This scope with `calls` per start state in place of its own, where it has any."""
        each = None if self.calls is None else tuple(calls)
        return dataclasses.replace(self, calls=each)

    def line(self):
        """The scope for reading, in one line."""
        return spell(self.json())


def spell(record):
    """A :meth:`Held.json` `record` for reading; ``unknown`` where there is none."""
    if not record:
        return "unknown"
    calls = record["calls"]
    each = "" if calls is None else f" {' '.join(map(str, calls))} calls"
    return f"{record['mode']}{each} ({record['why']})"


@functools.lru_cache(maxsize=4)
def _listed(path, _mtime):
    return read_songlengths(path)


def seconds(psid, song, hvsc=None):
    """The documented length in seconds of 0-based `song` of the SID file `psid`; None where
    `hvsc` (default the fixtures) has no Songlengths.md5 or it does not list the song.
    """
    path = pathlib.Path(FIXTURES if hvsc is None else hvsc) / LISTED
    if not path.is_file():
        return None
    listed = _listed(str(path), path.stat().st_mtime_ns)
    lengths = listed.get(hashlib.md5(psid).hexdigest(), ())
    return lengths[song] if song < len(lengths) else None


def documented(psid, song, hvsc=None):
    """The calls of play over the documented length of 0-based `song` of the SID file
    `psid` (:func:`song_calls`); None where `hvsc` (default the fixtures) has no
    Songlengths.md5 or it does not list the song. With a lengths file present,
    a song outside the tune raises ValueError."""
    path = pathlib.Path(FIXTURES if hvsc is None else hvsc) / LISTED
    if not path.is_file():
        return None
    return song_calls(psid, song + 1, _listed(str(path), path.stat().st_mtime_ns))


def held(ask, songs):
    """The :class:`Held` of `ask` (an :class:`Asked`, None the default) for the start
    states `songs`, each ``(SID file bytes, 0-based song)``. A length asked of a song with
    no documented one is forever, said on stderr."""
    ask = ask or Asked()
    if ask.calls is not None:
        one = isinstance(ask.calls, int)
        each = (ask.calls,) * len(songs) if one else tuple(ask.calls)
        if len(each) != len(songs):
            raise ValueError(f"{len(each)} call counts for {len(songs)} states")
        return Held(CALLS, each, "given")
    if (ask.mode or DEFAULT) == FOREVER:
        return Held(FOREVER, None, "asked" if ask.mode else "default")
    root = FIXTURES if ask.hvsc is None else ask.hvsc
    each = [documented(psid, song, ask.hvsc) for psid, song in songs]
    lacking = [str(i) for i, n in enumerate(each) if n is None]
    if lacking:
        why = f"no documented length of state {' '.join(lacking)} under {root}"
        print(f"scope: forever, {why}", file=sys.stderr)
        return Held(FOREVER, None, why)
    return Held(LENGTH, tuple(each), f"{LISTED.name} under {root}")


def certify(states, pc, volatile, scope):
    """awhbitahl's run facts (``runfacts.certify``) of `pc` called from each of the images
    `states` over `scope` (a :class:`Held`): its calls alone, or every call."""
    played = {} if scope.calls is None else {"calls": list(scope.calls)}
    return runfacts.certify(states, pc, volatile, **played)


def counts(text):
    """``--calls``' value: one count, or one per start state, comma-separated."""
    got = [int(n, 0) for n in text.split(",")]
    return got[0] if len(got) == 1 else tuple(got)


def arguments(parser, hvsc=True):
    """Add the scope's options to `parser`: ``--scope``, ``--calls`` and, with `hvsc`,
    ``--hvsc``."""
    parser.add_argument(
        "--scope",
        choices=MODES,
        help=f"the calls the facts hold over: {FOREVER}, every call (the default), or "
        f"each song's documented {LENGTH}",
    )
    parser.add_argument(
        "--calls",
        type=counts,
        help="the calls played from each start state (N, or N,N,... one per state), "
        "for a tune with no documented length",
    )
    if hvsc:
        parser.add_argument(
            "--hvsc", help="HVSC root (DOCUMENTS/Songlengths.md5): song lengths"
        )


def asked(args):
    """The :class:`Asked` of command line `args` (:func:`arguments`)."""
    return Asked(args.scope, args.calls, getattr(args, "hvsc", None))
