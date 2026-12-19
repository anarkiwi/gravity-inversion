"""Write every stage's product of a PSID's lift to a directory (docs/triage-tools.md).

stages.py SID --out DIR [--song N] [--no-synth] [--tables T] [--scope S] [--calls N]: one
lift as tools/transliterate.py does it, over the calls asked for (tools/runscope.py); the
certified facts, the synth result, darc-cyty's layout and cells, the lift's info and
construct records and the C. Exits 2 where the tune does not lift.
"""

import argparse
import hashlib
import importlib
import json
import pathlib
import pickle
import sys

from awhbitahl import facts as awfacts
from awhbitahl import synth
from darc_cyty import cells as dcells
from tqdm import tqdm

import ask
import lifterstamp
import runscope
import transliterate

SCHEMA = 1
#: The header name of a snapshot's C, and so its files' stem.
HEADER = "lift.h"
#: The kinds of fact element, as awhbitahl's ``facts.KINDS`` orders them.
KINDS = ("executed", "edge", "access", "slot", "base", "cell", "fetch", "scratch")
#: The certificate record fields of a snapshot's summary.
RECORD = ("entry", "form", "kind", "closed", "calls", "scope", "claim", "cost", "exact")
#: The files of a snapshot that hold a stage's product as JSON.
STAMP, STATES, FACTS, LAYOUT, CELLS = (
    "stamp.json",
    "states.json",
    "facts.json",
    "layout.json",
    "cells.json",
)
INFO, PROV, C, BECAUSE = "info.json", "info.prov.json", "lift.c", "because.json"
#: The pickles of a snapshot (`ask.snapshot`), read back only by the stack that wrote them.
FACTS_PKL, SYNTH_PKL = "facts.pkl", "synth.pkl"


class Bad(Exception):
    """Input a tool cannot use, with the one-line reason."""


def has(module, name=None):
    """Module `module`, or its attribute `name`; None where the installed stack lacks it."""
    try:
        got = importlib.import_module(module)
    except ImportError:
        return None
    return got if name is None else getattr(got, name, None)


def _keyed(placed, wide):
    return {
        (*k, *(x if wide else (x,))) for k, got in (placed or {}).items() for x in got
    }


def elements(facts):
    """``{kind: set of element keys}`` of `facts`: awhbitahl's ``facts.elements`` where the
    stack has it, else the same keys from the fields."""
    given = getattr(awfacts, "elements", None)
    if given is not None:
        return given(facts)
    return {
        "executed": {(pc,) for pc in facts.executed},
        "edge": set(facts.edges),
        "access": {(pc, s, a) for (pc, s), at in facts.accesses.items() for a in at},
        "slot": _keyed(facts.slots, False),
        "base": _keyed(facts.bases, True),
        "cell": {(a, v) for a, vs in (facts.cells or {}).items() for v in vs},
        "fetch": {(a, v) for a, vs in (facts.fetches or {}).items() for v in vs},
        "scratch": {(a,) for a in facts.scratch or ()},
    }


def listed(facts):
    """`elements` of `facts` as sorted lists; None where there are none."""
    if facts is None:
        return None
    return {
        kind: sorted([int(x) for x in key] for key in keys)
        for kind, keys in elements(facts).items()
    }


class Lifted(ask.Stack):
    """`ask.Stack` filled by one lift of the PSID (`transliterate.transliterate`), the lift
    writing its info to `info_path` and its construct records beside it."""

    def __init__(self, psid, info_path, synthetic=True, tables=None, scope=None):
        super().__init__(psid, scope)
        keep = {}
        self.c, self.h, info = transliterate.transliterate(
            psid,
            HEADER,
            tables=tables,
            synthetic=synthetic,
            info_path=info_path,
            keep=keep,
            scope=scope,
        )
        self.layout = keep.get("layout")
        vars(self).update(
            states=keep["states"],
            held=keep["scope"],
            facts=keep["facts"],
            info=info,
            synthesized=(keep.get("synth"), keep.get("bounds", {}), []),
        )


def facts_summary(stack):
    """The JSON summary of `stack`'s facts: the song set's, the synthetic runs' and the
    joined elements by kind, the scope held, each certificate record's `RECORD` fields,
    synth's sides and the stores its join leaves out."""
    song, got = stack.song, stack.synthesized[0]
    unproven = has("awhbitahl.synth", "unproven")
    left = {} if got is None or unproven is None else unproven(song, got)
    return {
        "schema": SCHEMA,
        "scope": stack.held.json(),
        "song": listed(song),
        "synthetic": None if got is None else listed(got.facts),
        "joined": None if got is None else listed(synth.join(song, got)),
        "certificates": [
            {k: rec[k] for k in RECORD if k in rec} for rec in song.certificates
        ],
        "sides": [
            [s.branch, s.target, s.outcome, s.why] for s in getattr(got, "sides", ())
        ],
        "left_out": {str(pc): sorted(at) for pc, at in sorted(left.items())},
    }


def addresses(stack):
    """The addresses a snapshot explains: the PSID's image and every address a certified
    access takes, ascending."""
    load, _, _, image = transliterate.psid_parts(stack.psid)
    taken = set().union(range(load, load + len(image)), *stack.song.accesses.values())
    return sorted(a for a in taken if 0 <= a < 0x10000)


def memory(layout, addrs):
    """``{file: text}`` of darc-cyty's model: `layout`, the cells of its facts alone
    (``cells.cells``) and, where the stack has ``because``, its record of each of `addrs`;
    nothing without a layout."""
    if layout is None:
        return {}
    cells = dcells.cells(layout)
    files = {LAYOUT: json.dumps(layout.json()), CELLS: json.dumps(cells.json())}
    because = has("darc_cyty.because", "because")
    if because is not None:
        records = {
            str(a): because(layout, cells, a)
            for a in tqdm(addrs, desc="because", unit="byte", leave=False)
        }
        files[BECAUSE] = json.dumps({"schema": SCHEMA, "records": records})
    return files


def stamp(psid, options):
    """The snapshot's identity: the PSID's digest, the `options` of its lift and each
    lifting package's version and source digest (`lifterstamp.identity`)."""
    rows = (line.split() for line in lifterstamp.identity().splitlines())
    return {
        "schema": SCHEMA,
        "sid": hashlib.sha256(psid).hexdigest(),
        **options,
        "lifter": {name: [version, sha] for name, version, _, sha in rows},
    }


def states_summary(stack):
    """Each start state of `stack` in the facts' order: its index, label and digest."""
    return [
        {
            "state": i,
            "label": s.label,
            "digest": hashlib.sha256(bytes(s.memory)).hexdigest(),
        }
        for i, s in enumerate(stack.states)
    ]


def snapshot(psid, out, song=None, synthetic=True, tables=None, *, scope=None):
    """Lift `psid` once and write its stages into directory `out`: the names written. `song`
    (0-based, default the start song) picks the header; `synthetic`, `tables` and `scope` as
    `transliterate.transliterate` takes them."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tqdm(total=3, desc="stages", unit="stage") as steps:
        stack = Lifted(psid, out / INFO, synthetic, tables, scope)
        steps.update()
        headers = stack.info["headers"]
        if song is not None and song not in headers:
            raise Bad(f"no song {song}: the header has {sorted(headers)}")
        done = ask.snapshot(stack, out)
        options = {"song": song, "synthetic": synthetic, "tables": tables}
        options["scope"] = stack.held.json()
        files = {
            STAMP: json.dumps(stamp(psid, options)),
            STATES: json.dumps(states_summary(stack)),
            FACTS: json.dumps(facts_summary(stack)),
            C: stack.c,
            HEADER: stack.h if song is None else headers[song],
        }
        steps.update()
        files.update(memory(stack.layout, addresses(stack)))
        for name, text in files.items():
            (out / name).write_text(text, encoding="utf-8")
        steps.update()
    prov = [PROV] if (out / PROV).exists() else []
    return sorted({*done, *files, *prov})


class Snapshot:
    """A snapshot directory read back: JSON files by name, pickles where this stack loads
    them."""

    def __init__(self, path):
        self.path = pathlib.Path(path)
        if not (self.path / INFO).is_file():
            raise Bad(f"{path}: no snapshot ({INFO} missing)")

    def json(self, name, default=None):
        """The JSON of file `name`; `default` where the snapshot lacks it."""
        path = self.path / name
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise Bad(f"{path}: {e}") from e

    def text(self, name):
        """The text of file `name`; empty where the snapshot lacks it."""
        path = self.path / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def pickle(self, name):
        """The object pickled in file `name`; None where it is absent or this stack cannot
        load it."""
        path = self.path / name
        if not path.exists():
            return None
        try:
            return pickle.loads(path.read_bytes())
        except Exception:  # pylint: disable=broad-exception-caught
            return None


def main(argv=None):
    """Write the snapshot the command line names; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("sid", type=pathlib.Path)
    p.add_argument("--out", type=pathlib.Path, required=True, help="snapshot directory")
    p.add_argument("--song", type=int, help="0-based song whose header is written")
    p.add_argument("--no-synth", action="store_true", help="the song set's facts alone")
    p.add_argument(
        "--tables", help="detected (default), none, or a declared layout's path"
    )
    runscope.arguments(p)
    args = p.parse_args(argv)
    try:
        psid = args.sid.read_bytes()
        tables = transliterate.tables_arg(args.tables)
        scope = runscope.asked(args)
        names = snapshot(
            psid, args.out, args.song, not args.no_synth, tables, scope=scope
        )
    except Bad as e:
        print(f"stages.py: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # pylint: disable=broad-exception-caught
        print(f"stages.py: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    held = runscope.spell(json.loads((args.out / FACTS).read_text("utf-8"))["scope"])
    print(f"{args.out}: {' '.join(names)}\nscope {held}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
