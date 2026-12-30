"""The calls of play a tune's run facts are held over (docs/scope.md).

`length`: each song's documented length, the calls HVSC's Songlengths.md5 gives it at the
tune's cadence, or its first seconds where a limit is given; `forever`: every call; a count
given by the caller for a tune with no entry.
Forever is the default; a length or a count is held only when asked. A tune asked for its
length that has none falls back to forever, and says so.
"""

import dataclasses
import functools
import hashlib
import math
import os
import pathlib
import sys

from deity_informant_evidence import runfacts
from pysidtracker.songlength import read_songlengths, song_calls

LENGTH, FOREVER, CALLS = "length", "forever", "calls"
MODES = (LENGTH, FOREVER)
#: The scope held where none is asked for: every call. A length is held only when asked.
DEFAULT = FOREVER
#: The volatile bytes whose every answer a certificate holds for: voice 3's oscillator and
#: envelope, the half-open span of `$D41B` and `$D41C`.
INPUTS = ((0xD41B, 0xD41D),)
#: The HVSC root read where none is given: the fixtures `make fixture` fetches.
FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "fixtures"
#: The one cache the machines of a lift and of its replay start from (pysidtracker's): the
#: booted KERNAL's RAM, which an RSID's init may read, is in it.
os.environ.setdefault("PYSID_TUNECACHE", str(FIXTURES / "tunecache"))
#: The documented lengths' file under an HVSC root.
LISTED = pathlib.PurePath("DOCUMENTS", "Songlengths.md5")


@dataclasses.dataclass(frozen=True)
class Asked:
    """The scope a caller asks for: `mode` (`LENGTH` or `FOREVER`, None the default), or
    `calls`, one count or one per start state; `hvsc` the root whose Songlengths.md5 gives
    the documented lengths (None the fixtures); `limit` the seconds of machine time a
    length is held to at most, and is where none is documented."""

    mode: str = None
    calls: object = None
    hvsc: object = None
    limit: float = None

    @property
    def root(self):
        """The HVSC root the documented lengths are read from."""
        return FIXTURES if self.hvsc is None else self.hvsc

    def source(self):
        """What gives a length, in a few words."""
        most = "" if self.limit is None else f", at most {self.limit:g} s"
        return f"{LISTED.name} under {self.root}{most}"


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


def seconds(psid, song, hvsc=None, limit=None):
    """The documented length in seconds of 0-based `song` of the SID file `psid`, at most
    `limit`; where `hvsc` (default the fixtures) has no Songlengths.md5 or it does not list
    the song, `limit`."""
    path = pathlib.Path(FIXTURES if hvsc is None else hvsc) / LISTED
    lengths = ()
    if path.is_file():
        listed = _listed(str(path), path.stat().st_mtime_ns)
        lengths = listed.get(hashlib.md5(psid).hexdigest(), ())
    known = [*lengths[song : song + 1], *([] if limit is None else [limit])]
    return min(known, default=None)


def documented(psid, song, hvsc=None, limit=None):
    """The calls of play over the :func:`seconds` of 0-based `song` of the SID file `psid`
    (:func:`song_calls`), None where it has none. A song with a length that is outside the
    tune raises ValueError."""
    length = seconds(psid, song, hvsc, limit)
    key = hashlib.md5(psid).hexdigest()
    lengths = {} if length is None else {key: [length] * (song + 1)}
    return song_calls(psid, song + 1, lengths)


def held(ask, songs, count=documented):
    """The :class:`Held` of `ask` (an :class:`Asked`, None the default) for the start
    states `songs`, each ``(SID file bytes, 0-based song)``, a length as `count` gives it
    (:func:`documented`'s calls, or :func:`seconds`). A length asked of a song with no
    documented one is forever, said on stderr."""
    ask = ask or Asked()
    if ask.calls is not None:
        one = isinstance(ask.calls, int)
        each = (ask.calls,) * len(songs) if one else tuple(ask.calls)
        if len(each) != len(songs):
            raise ValueError(f"{len(each)} call counts for {len(songs)} states")
        return Held(CALLS, each, "given")
    if (ask.mode or DEFAULT) == FOREVER:
        return Held(FOREVER, None, "asked" if ask.mode else "default")
    each = [count(psid, song, ask.hvsc, ask.limit) for psid, song in songs]
    lacking = [str(i) for i, n in enumerate(each) if n is None]
    if lacking:
        why = f"no documented length of state {' '.join(lacking)} under {ask.root}"
        print(f"scope: forever, {why}", file=sys.stderr)
        return Held(FOREVER, None, why)
    return Held(LENGTH, tuple(each), ask.source())


def certify(states, pc, volatile, scope):
    """deity_informant_evidence's run facts (``runfacts.certify``) of `pc` called from each of
    the images
    `states` over `scope` (a :class:`Held`): its calls alone, or every call, each load of
    voice 3's oscillator and envelope any byte."""
    played = {} if scope.calls is None else {"calls": list(scope.calls)}
    return runfacts.certify(states, pc, volatile, inputs=INPUTS, **played)


def counts(text):
    """``--calls``' value: one count, or one per start state, comma-separated."""
    got = [int(n, 0) for n in text.split(",")]
    return got[0] if len(got) == 1 else tuple(got)


def positive(text):
    """``--limit``'s value: a number of seconds above 0."""
    if not 0 < (value := float(text)) < math.inf:
        raise ValueError(text)
    return value


def arguments(parser, hvsc=True):
    """Add the scope's options to `parser`: ``--scope``, ``--calls``, ``--limit`` and, with
    `hvsc`, ``--hvsc``."""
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
    parser.add_argument(
        "--limit",
        type=positive,
        metavar="SECONDS",
        help=f"with --scope {LENGTH}, the machine time each song is played for at most, "
        "and for where its length is not documented",
    )
    if hvsc:
        parser.add_argument(
            "--hvsc", help="HVSC root (DOCUMENTS/Songlengths.md5): song lengths"
        )


def asked(args, hvsc=None):
    """The :class:`Asked` of command line `args` (:func:`arguments`), its root `hvsc` where
    they have none."""
    if args.limit is not None and (args.scope != LENGTH or args.calls is not None):
        raise SystemExit(f"--limit is of --scope {LENGTH}, without --calls")
    return Asked(args.scope, args.calls, getattr(args, "hvsc", hvsc), args.limit)
