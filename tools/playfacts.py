"""Play's run facts of a PSID over a scope, with what they cost (docs/scope.md).

playfacts.py SID... [--scope S] [--calls N] [--hvsc ROOT] [--json PATH]: per tune the scope
held, the seconds `transliterate.play_facts` took and each start state's record; exits 1
where some tune's facts are refused.
"""

import argparse
import json
import pathlib
import sys
import time

from awhbitahl import runfacts
from tqdm import tqdm

import runscope
import transliterate

#: The fields of a state's record shown, where the stack gives them.
RECORD = ("form", "calls", "scope", "exact")


def measure(psid, scope=None):
    """The record of `psid`'s play facts over `scope` (a :class:`runscope.Asked`): the
    scope held, the seconds certification took, each state's song and :data:`RECORD`
    fields with the facts' element counts, or `refused` with the reason."""
    states = transliterate.song_states(psid)
    held = transliterate.play_scope(states, psid, scope=scope)
    out = {"scope": held.json(), "states": len(states)}
    start = time.monotonic()
    try:
        play = transliterate.psid_parts(psid)[2]
        facts = transliterate.play_facts(states, play, held)
    except runfacts.Unproven as e:
        return out | {"seconds": round(time.monotonic() - start, 2), "refused": str(e)}
    out["seconds"] = round(time.monotonic() - start, 2)
    out["executed"], out["edges"] = len(facts.executed), len(facts.edges)
    out["accesses"] = sum(len(at) for at in facts.accesses.values())
    out["records"] = [
        {"song": s.label} | {k: rec[k] for k in RECORD if k in rec}
        for s, rec in zip(states, facts.certificates)
    ]
    return out


def line(name, rec):
    """One line of `rec` (:func:`measure`) for tune `name`."""
    head = f"{name}: scope {runscope.spell(rec['scope'])}; {rec['seconds']}s"
    if "refused" in rec:
        return f"{head}; refused: {rec['refused']}"
    forms = sorted({r.get("form", "?") for r in rec["records"]})
    calls = sum(r["calls"] for r in rec["records"])
    return (
        f"{head}; {rec['states']} states, {calls} calls, forms {' '.join(forms)}; "
        f"{rec['executed']} instructions, {rec['accesses']} accesses"
    )


def main(argv=None):
    """Measure the command line's tunes; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("sid", type=pathlib.Path, nargs="+")
    p.add_argument("--json", type=pathlib.Path, help="write every record here")
    runscope.arguments(p)
    args = p.parse_args(argv)
    out = {}
    for path in tqdm(args.sid, desc="tunes", unit="tune"):
        out[str(path)] = measure(path.read_bytes(), runscope.asked(args))
        print(line(path.stem, out[str(path)]), flush=True)
    if args.json:
        args.json.write_text(json.dumps(out, indent=1), "utf-8")
    return int(any("refused" in rec for rec in out.values()))


if __name__ == "__main__":
    sys.exit(main())
