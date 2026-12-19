"""Entry points of a player beyond init and play, certified as a host calls them.

The ``JMP abs`` slots at the image's load address (:func:`image`) name the player's
other entries (stop, sound effect, volume, tempo); each is certified from every song state with
``A = 0`` (awhbitahl's ``runfacts.certify``), what it runs beyond play its own code.
"""

import numpy as np
from awhbitahl import runfacts

import runscope
from jennings_handler.load import sid_image
from tqdm import tqdm
from vagrant_moses.c64 import psid_iomap
from vagrant_moses.memmap import VOLATILE

#: The most ``JMP abs`` slots read at the load address.
MOST_SLOTS = 16


def image(psid):
    """The dejennings ``Image`` of `psid` (jennings-handler's ``sid_image``: init and play), with
    an entry ``slot`` for each ``JMP abs`` of the run at the load address whose target is
    loaded."""
    img = sid_image(psid)
    loaded = img.loaded()
    at = img.header["load"]
    for _ in range(MOST_SLOTS):
        if img.mem[at] != 0x4C or not loaded[at : at + 3].all():
            break
        if not loaded[int(img.mem[at + 1]) | int(img.mem[at + 2]) << 8]:
            break
        img.entry(at, "slot", img.ports.get(at, psid_iomap(at)))
        at += 3
    return img


def found(psid, executed=frozenset()):
    """``[{slot, target, kind}]`` of the ``JMP abs`` slots at the load address of `psid`
    (:func:`image`), ascending: `kind` ``init`` or ``play`` (the header's), ``code`` (a start of
    `executed`) or ``unrun``."""
    img = image(psid)
    named = {}
    for addr, why in img.entries.items():
        for w in ("init", "play"):
            if w in why:
                named.setdefault(addr, w)
    out = []
    for slot in sorted(a for a, why in img.entries.items() if "slot" in why):
        target = int(img.mem[slot + 1]) | int(img.mem[slot + 2]) << 8
        kind = named.get(target, "code" if target in executed else "unrun")
        out.append({"slot": slot, "target": target, "kind": kind})
    return out


def run(states, slots, scope, executed=frozenset()):
    """{slot: record} of each of `slots` (:func:`found`) but init and play, certified from
    every image of `states` with ``A = 0`` over `scope` (a :class:`runscope.Held` of them):
    ``ran`` the instructions it runs that `executed` does not hold, with its ``facts``; or
    ``unproven`` with the reason."""
    out = {}
    mems = [getattr(s, "memory", s) for s in states]
    for s in tqdm([s for s in slots if s["kind"] not in ("init", "play")], "entries"):
        try:
            facts = runscope.certify(mems, s["slot"], VOLATILE, scope)
        except (runfacts.Unproven, RuntimeError) as e:
            out[s["slot"]] = {"unproven": str(e)}
            continue
        ran = np.setdiff1d(sorted(facts.executed), sorted(executed)).tolist()
        out[s["slot"]] = {"ran": ran, "facts": facts}
    return out
