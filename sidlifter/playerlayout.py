"""What a known tracker calls its player's data, for table analysis.

pysidtracker's format registry names the tracker of a tune, ``tablesources`` places its tables,
and :func:`tables` spells them as :class:`Table`.
"""

import dataclasses
import functools
import sys

from deity_informant_6502.isa import OPCODES
from pysidtracker import SidParseError
from pysidtracker.errors import SidError
from pysidtracker.formats import find_format

from sidlifter import tablesources
from sidlifter.csyntax import slug

# pylint: disable=import-outside-toplevel

#: The endings of the low and high halves of a pair.
HALVES = ("_lo", "_hi")
#: What a reader raises where a tune's player lacks what it reads.
MISSING = (SidError, ValueError, LookupError, TypeError)


@dataclasses.dataclass(frozen=True)
class Enum:
    """What the numbers ``values`` (``{number: name}``) of one kind, ``name``, are called: an
    effect's or a command's."""

    name: str
    values: dict = dataclasses.field(compare=False)
    pairs: tuple = dataclasses.field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "pairs", tuple(sorted(self.values.items())))


@dataclasses.dataclass(frozen=True)
class Table:  # pylint: disable=too-many-instance-attributes
    """``length`` bytes of one table or variable, ``stride`` apart from ``address``.

    The code may index it from up to ``before`` bytes below ``address``; ``points`` is what to
    call the data the pointers it holds lead to. Its bytes are ``values``; it is indexed by
    ``index``, number ``n`` reading the byte at ``address - before + n * stride``."""

    address: int
    length: int
    name: str
    stride: int = 1
    before: int = 0
    points: str = ""
    values: Enum | None = None
    index: Enum | None = None

    @property
    def places(self):
        """The addresses of its bytes."""
        return range(
            self.address, self.address + self.length * self.stride, self.stride
        )

    def spelled(self, k):
        """The name of what starts at element ``k``, or ``-k`` bytes below the first."""
        half = next((h for h in HALVES if self.name.endswith(h)), "")
        at = f"_at{k}" if k > 0 else f"_less{-k}" if k else ""
        return self.name.removesuffix(half) + at + half


def _state(label, at, count=1, stride=1):
    """The region of a player's variable."""
    out = tablesources.region(label, at, count, "variable", stride)
    return out | {"stride": stride, "role": "state"}


def _defmon(psid):
    """The song's tables and every variable ``pydefmon`` places: the voices', the arranger's
    and filter's, each reader's and the copies it makes of its pattern pointer."""
    from pydefmon import spec

    places = tablesources.defmon_facts(psid)[3].binding
    kept = {}
    for key, at in spec.state_addresses(places).items():
        for end, a in zip(HALVES if len(at) == 2 else ("",), at):
            kept.setdefault(key.split(".")[-1] + end, []).append(a)
    pointers = [f"{name}_lo" for name in ("ptr", "copy1", "copy2", "copy3")]
    copies = [*pointers[1:], "copy1_hi", "copy2_hi", "copy3_hi"]
    for name in [*copies, "flag", "gate_a", "gate_b", "gate_n"]:
        kept[name] = [places[name] + i * spec.READER_STRIDE for i in range(3)]
    kept |= {name: [places[name]] for name in ("op_lo", "op_hi")}

    def song():
        for r in tablesources.defmon(psid)["regions"]:
            of = r.get("target_of", ())
            more = [kept[p][0] for p in pointers] if places["pat_lo"] in of else []
            yield r | {"target_of": [*of, *more]}

    yield song
    yield lambda: [
        _state(name, at[0], len(at), at[1] - at[0] if at[1:] else 1)
        for name, at in kept.items()
    ]


def _labelled(labels, code, mem, channels=3):
    """The tables and channel variables of GoatTracker's player.s among its `labels` in the span
    `code`, and the variables it keeps in the immediate operands of its instructions, each
    called what labels the instruction."""
    for name, end in tablesources.gt2_ends(labels, code).items():
        at = labels[name]
        if name.startswith("mt_chn"):
            yield _state(name, at, channels, tablesources.GT2_GROUP)
        elif name.endswith(("tbl", "tbllo", "tblhi")):
            yield tablesources.region(name, at, end - at)
        elif OPCODES[mem[at]][1] == "imm":
            yield _state(name, at + 1)


def _goattracker(psid):
    """The song's tables and the player's."""
    model, found = tablesources.gt2_found(psid)
    mem, lay = bytes(model.image.mem), model.info.layout
    yield lambda: tablesources.gt2_song(lay, mem)
    yield lambda: _labelled(found.symbols, model.info.code, mem, lay.channels)


def _goattracker1(psid):
    """The song's tables, the player's and the operands it modifies."""
    from pygoattracker import gt1, gt1spec
    from pysidtracker import SidImage

    song = gt1.decompile_gt1(psid)
    mem, ref, base = SidImage.from_sid(psid).mem, song.ref, song.address
    labels = {name: base + at for name, at in ref.labels.items()}
    places = gt1spec.layout(gt1spec.locate(mem, base + ref.play_entry), mem)

    def tune():
        lay, rows = song.layout(), len(song.wavetable)
        stride, count = len(gt1.Gt1Instrument().to_bytes()), len(song.instruments)
        fields = [f.name for f in dataclasses.fields(gt1.Gt1Instrument)][:stride]
        start = lay["instad"] + stride
        at = {f"ins_{f}": start + i for i, f in enumerate(fields)}
        yield tablesources.records("ins", at, stride, count)
        yield tablesources.region("wavetbl", lay["wavetbl"] + 1, rows)
        yield tablesources.region("notetbl", lay["notetbl"] + 1, rows)
        bias = ref.song_bias
        for name, body, low in (("songtbl", "songs", bias), ("patttbl", "patterns", 0)):
            lo, hi = lay[f"{name}lo"] + low, lay[f"{name}hi"] + low
            yield tablesources.addr_table(name, lo, hi, range(hi - lo))
            yield tablesources.stream(body, [(lay[body], lay[body] + 1)], [lo], "")

    yield tune
    yield lambda: _labelled(labels, (base, base + ref.length), mem)
    yield lambda: [_state(name, places[name]) for name in gt1spec.OPERANDS[ref.family]]


def _sidwizard(psid):
    """The player's tables and variables, the song's, and its chords and tempo programs."""
    found, mem = tablesources.sw_found(psid)
    yield lambda: tablesources.sw_player(found, mem)[0]
    yield lambda: tablesources.sw_song(psid)
    yield lambda: tablesources.sw_tempo_chords(psid, mem)[0]


@functools.cache
def _commands():
    """GoatTracker 2's pattern commands."""
    from pygoattracker import constants

    named = {v: k for k, v in vars(constants).items() if k.startswith("CMD_")}
    return Enum("command", named)


#: Of each format: what gives the readers of its parts, how it ends the halves of a pair, the
#: bytes below a table its code may index it from, the names its readers' labels take, and the
#: enumerations of its tables.
FORMATS = {
    "defmon": (
        _defmon,
        (),
        1,
        {"v1": "column1", "v2": "column2", "v3": "column3", "dl": "delay"},
        {},
    ),
    "goattracker1": (_goattracker1, (("lo", "hi"),), 8, {}, {}),
    "goattracker2": (
        _goattracker,
        (("lo", "hi"),),
        1,
        {},
        {
            "chnfx": {"values": _commands},
            "chnnewfx": {"values": _commands},
            "tick0jumptbl": {"index": _commands},
            "effectjumptbl": {"index": _commands},
        },
    ),
    "sidwizard": (
        _sidwizard,
        (("lo", "hi"), ("l", "h")),
        2,
        {"PWLOGHO": "pwgho_lo", "PWHIGHO": "pwgho_hi"},
        {},
    ),
}


def _spelled(label, names):
    """A reader's `label` as a C name."""
    text = label.removeprefix("mt_").removesuffix(" bodies")
    return names.get(text) or slug(text).lower()


def _parts(region):
    """``(label, address, length, stride)`` of each table of a reader's `region`."""
    kind, at, n = region["kind"], region["addr"], region["count"]
    label = region["labels"][0]
    if kind == "addr_table":
        yield f"{label}_lo", at, n, 1
        yield f"{label}_hi", region["hi"], n, 1
    elif kind == "words":
        yield f"{label}_lo", at, n, 2
        yield f"{label}_hi", at + 1, n, 2
    elif kind == "variable":
        yield label, at, n, region["stride"]
    elif "fields" in region:
        for f in region["fields"]:
            yield f["labels"][0], at + f["offset"], n, region["stride"]
    elif kind != "parallel":
        yield label, at, region["size"], 1
    for v in region.get("views", ()):
        yield v["labels"][0], v["addr"], v["size"], 1


def _paired(names, endings):
    """``{name: (base, ending)}`` of the `names` that are both halves of a pair ended in one
    of `endings` or :data:`HALVES`."""
    out = {}
    for ends in (HALVES, *endings):
        for name in names:
            base = name.removesuffix(ends[0])
            pair = [base + e for e in ends]
            if base and name == pair[0] and pair[1] in names and name not in out:
                out |= {p: (base, e) for p, e in zip(pair, HALVES)}
    return out


def _placed(regions, before, names):
    """``{address: (name, shape)}`` of the tables of `regions`, the first at each address."""
    found = {}
    for r in regions:
        low = 0 if r.get("role") == "state" else before
        for label, at, n, stride in _parts(r):
            if n > 0:
                shape = {"length": n, "stride": stride, "before": min(low, at)}
                found.setdefault(at, (_spelled(label, names), shape))
    return found


def tables(regions, endings=(), before=0, names=None, enums=None):
    """The :class:`Table` list of ``tablesources``' `regions`; `endings`, `before`, `names` and
    `enums` are as in :data:`FORMATS`."""
    found, out = _placed(regions, before, names or {}), {}
    pairs = _paired({name for name, _ in found.values()}, endings)
    halves = {at: pairs.get(name, (name, "")) for at, (name, _) in found.items()}
    leads = {
        halves[at][0]: _spelled(r["labels"][0], names or {})
        for r in regions
        for at in r.get("target_of", ())
        if at in halves
    }
    for at, (name, shape) in sorted(found.items()):
        kinds = {key: make() for key, make in (enums or {}).get(name, {}).items()}
        base, end = halves[at]
        points = leads.get(base, "")
        out.setdefault(
            base + end, Table(at, name=base + end, points=points, **shape, **kinds)
        )
    return list(out.values())


def layout(psid):
    """The :class:`Table` list of the tracker that made `psid`, less the parts of its player the
    readers do not find; None where no installed format with a reader recognises it."""
    try:
        name = find_format(psid).name
    except SidParseError:
        return None
    if name not in FORMATS:
        return None
    parts, *spelling = FORMATS[name]
    regions = []
    try:
        for part in parts(psid):
            try:
                regions += part()
            except MISSING as exc:
                print(f"{name}: a part has no names: {exc!r}", file=sys.stderr)
    except MISSING as exc:
        print(f"{name}: no names: {exc!r}", file=sys.stderr)
    return tables(regions, *spelling) or None
