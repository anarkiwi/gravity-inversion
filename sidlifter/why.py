"""Why an address, pc, line, C name or set of copies of a snapshot is what it is.

why.py DIR QUERY [--json] [--expect song|synthetic|none]: the chain from the C construct to
the facts behind it to their origin, one line per link (docs/triage-tools.md). Exits 0 where
answered, 1 where `--expect` names another origin than the chain ends in, 2 on bad input.
"""

import argparse
import json
import pathlib
import sys
from collections import defaultdict
from functools import cached_property

from jennings_handler import triage

from sidlifter import (
    memorysites,
    runscope,
    emitmetrics,
    stages,
)
from sidlifter.stages import Bad

#: The origin kinds of a fact, strongest first: the chain ends in the first one found.
KINDS = ("song", "synthetic", "none")
#: A query: an optional form, then a number or a C name.
FORMS = ("addr", "stride", "end", "pc", "line", "fold", "name")
#: The facts of a group printed as text; ``--json`` holds them all.
SHOWN = 12
#: The synthetic runs of one fact printed as text.
RUNS = 2
EVIDENCE = "deity-informant-evidence 0.1.0"


def number(text):
    """The integer `text` spells (decimal, ``0x`` or ``$`` hexadecimal); None where none."""
    text = text.strip().lower()
    try:
        return int(text[1:], 16) if text.startswith("$") else int(text, 0)
    except ValueError:
        return None


def hx(addr):
    """`addr` as ``$XXXX``, an inclusive range ``[lo, hi]`` as ``$XXXX-$XXXX``."""
    if isinstance(addr, int):
        return f"${addr:04X}"
    return "-".join(f"${a:04X}" for a in addr)


def hxs(addrs):
    """`addrs` as ``$XXXX``, space-separated."""
    return " ".join(hx(a) for a in addrs)


def bounds(query):
    """Parse an increasing, half-open range in the machine address space."""
    args = tuple(map(number, query.split(":")[1:]))
    if len(args) == 2:
        args += (1,)
    if (
        len(args) != 3
        or None in args
        or not (0 <= args[0] < args[1] <= 65536 and args[2] > 0)
    ):
        raise Bad("range:START:STOP[:STEP] needs increasing bounds and a positive step")
    return args


def parse(query):
    """``(form, value)`` of `query`: a number alone is an address, a name alone a C name."""
    query = query.strip()
    if query.startswith("load:"):
        pair = tuple(map(number, query.split(":")[1:]))
        if len(pair) != 2 or None in pair or min(pair) < 1:
            raise Bad("load:LINE:COLUMN needs two positive positions")
        return "_load", pair
    if query.startswith("range:"):
        return "_span", bounds(query)
    form, _, rest = query.partition(":")
    if form not in FORMS or not rest:
        form, rest = None, query
    n = number(rest)
    if form is None:
        return ("addr", n) if n is not None else ("name", rest)
    if form == "name":
        return form, rest
    if n is None:
        raise Bad(f"{query}: {form} takes a number")
    return form, n


def element(kind, key):
    """The named fields of element `key` of `kind`."""
    names = {
        "executed": ("pc",),
        "edge": ("pc", "to"),
        "access": ("pc", "store", "addr"),
    }
    return dict(zip(names[kind], key))


def spell(kind, key):
    """Element `key` of `kind` for reading."""
    if kind == "executed":
        return f"executed {hx(key[0])}"
    if kind == "edge":
        return f"edge {hx(key[0])}->{hx(key[1])}"
    return f"{'store' if key[1] else 'load'} {hx(key[0])} of {hx(key[2])}"


def spell_origin(origin):
    """One origin record of deity_informant_evidence's ``factsources`` for reading."""
    if origin["origin"] == "song":
        routes = ", ".join(
            f"{e['route']} {e['exact']}" for e in origin.get("entries", ())
        )
        return f"song state {origin['state']}" + (f" ({routes})" if routes else "")
    side = "->".join(hx(a) for a in origin["side"])
    changed = "; ".join(
        f"{hx(c['loc'])}&{c['mask']:02X}={c['value']:02X} {c['kind']}, stored by "
        + (", ".join(sorted({s["origin"] for s in c["stores"]})) or "none")
        for c in origin["changed"]
    )
    return (
        f"synthetic run {origin['run']} of side {side} from state {origin['source']} "
        f"call {origin['call']}, changed {changed or 'nothing'}"
    )


class Origins(triage.Evidence):
    """Render shared evidence as links to the lift's facts and synth runs."""

    def __init__(self, snap):
        summary = snap.json(stages.FACTS, {})
        super().__init__(summary)
        self.scope = summary.get("scope")
        self.left_out = summary.get("left_out", {})
        self.needs = None
        song = snap.pickle(stages.FACTS_PKL)
        self.states = getattr(song, "states", ())
        make = stages.has("deity_informant_evidence.factsources", "Sources")
        if make is None:
            self.needs = EVIDENCE
            return
        synthetic = snap.pickle(stages.SYNTH_PKL)
        if not summary and synthetic is None and song is None:
            self.needs = stages.FACTS
            return
        if synthetic is None and summary.get("synthetic") is not None:
            self.needs = stages.SYNTH_PKL
            return
        try:
            self.sources = make(synthetic or song)
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.needs = f"{EVIDENCE} facts ({type(e).__name__}: {e})"

    def _plain(self, kind, key, origin):
        states = [
            i
            for i, acc in enumerate(self.states)
            if kind == "access" and key[2] in acc.get((key[0], bool(key[1])), ())
        ]
        said = origin
        if origin == "song" and states:
            said += f" state {' '.join(map(str, states))}"
        if origin != "none":
            lacking = "route" if origin == "song" else "run and changed bytes"
            said += f" ({lacking}: needs {self.needs})"
        return said

    @staticmethod
    def _sourced(origins):
        song = [o for o in origins if o["origin"] == "song"]
        runs = [o for o in origins if o["origin"] != "song"]
        said = [spell_origin(o) for o in (song or runs[:RUNS])]
        if len(runs) > (0 if song else RUNS):
            said.append(f"{len(runs) - (0 if song else RUNS)} more synthetic runs")
        return "; ".join(said) or "none"

    def record(self, kind, key, role=None):
        """Render the evidence for an element in its role in the lift."""
        rec = super().record(kind, key)
        said = (
            self._plain(kind, key, rec["origin"])
            if self.sources is None
            else self._sourced(rec["origins"])
        )
        text = f"fact {spell(kind, key)}: {said}"
        if rec["left_out"]:
            text += f"; left out of the join: {rec['left_out']}"
        elif rec["origin"] != "none" and not rec["joined"]:
            text += "; not in the lift's facts"
        return {
            "link": "fact",
            "role": role,
            "kind": kind,
            "element": element(kind, key),
            **{k: rec[k] for k in ("origin", "origins", "joined", "left_out")},
            "text": text,
        }

    def side(self, branch, target):
        """The link of synth's side `branch` to `target`; None where synth has none."""
        if (branch, target) not in self.sides:
            return None
        how, why = self.sides[(branch, target)]
        return {
            "link": "side",
            "side": [branch, target],
            "outcome": how,
            "why": why,
            "text": f"side {hx(branch)}->{hx(target)}: {how}, {why}",
        }

    def sides_at(self, branch):
        """The links of every side of synth's at `branch`, by target."""
        return [self.side(b, t) for b, t in sorted(self.sides) if b == branch]

    def table_links(self, addr):
        """The links of each dispatch table synth was given that holds `addr`: the patched
        transfer, the operand byte its load stores, the table's extent and which entry
        `addr` is."""
        got = []
        for row in self.tables(addr):
            used = "an entry" if row.pop("used") else "outside the entries"
            text = (
                f"dispatch table of {hx(row['pc'])}: {hx(addr)} is {used} ({row['entry']}) of "
                f"{hx(row['table'])}, loaded at {hx(row['load'])} into operand {hx(row['operand'])}"
            )
            got.append({"link": "dispatch", **row, "text": text})
        return got

    def varied(self, addr):
        """The link of what makes synth vary `addr`; None where the stack cannot say."""
        if self.sources is None or getattr(self.sources, "syn", None) is None:
            return None
        got = self.sources.varied(addr)
        if not got["runs"] and all(s["origin"] == "none" for s in got["stores"]):
            return None
        stores = ", ".join(
            f"{'-' if s['pc'] is None else hx(s['pc'])} {s['origin']}"
            + (" unproven" if s.get("unproven") else "")
            for s in got["stores"]
        )
        kinds = {}
        for r in got["runs"]:
            kinds.setdefault(r.get("kind"), []).append(f"run {r['run']}")
        runs = (
            "; ".join(
                ", ".join(rs) + (f" as {k}" if k else "") for k, rs in kinds.items()
            )
            or "no run"
        )
        return {
            "link": "varied",
            **got,
            "text": f"synth varies {hx(addr)}: stores {stores}; changed by {runs}",
        }


def owner(functions, name):
    """The lifted function of the provenance `functions` that C function `name` is, or is
    a piece of; None where none."""
    owners = [fn for fn, row in functions.items() if name in row.get("pieces", ())]
    if owners:
        return owners[0] if len(owners) == 1 else None
    while name:
        if name in functions:
            return name
        name = name.rpartition("_")[0]
    return None


def construct_link(rec):
    """The link of one construct record of the lift."""
    where = f" in {rec['function']}" if rec.get("function") else ""
    lines = " ".join(map(str, rec["lines"][:SHOWN])) or "-"
    edge = (
        f", edge {hx(rec['edge'][0])}->{hx(rec['edge'][1])}" if rec.get("edge") else ""
    )
    return {
        "link": "construct",
        **rec,
        "text": f"{rec['construct']} {rec['c']}{where} lines {lines}: rule {rec['rule']}, "
        f"from {rec['from']}, pcs {hxs(rec['pcs'][:SHOWN]) or '-'}{edge}",
    }


def fact_keys(rec):
    """``[(kind, key)]`` of the facts a construct record names: its accesses and edges, else
    its instructions as executed."""
    got = []
    for f in rec.get("facts", ()):
        if f["kind"] == "access":
            got.append(("access", (f["pc"], bool(f["store"]), f["addr"])))
        elif f["kind"] == "edge":
            got.append(("edge", (f["pc"], f["to"])))
    return got or [("executed", (pc,)) for pc in rec["pcs"]]


def allocations(info, addr):
    """Actual element offsets, including state-specific window bases."""
    for name, (low, high) in info.get("memory", {}).items():
        if not emitmetrics.contains(info, name, addr):
            continue
        indices = info.get("indices", {}).get(name)
        stride = info.get("strides", {}).get(name, 1)
        windows = info.get("windows", {}).get(name, {None: (low, high)})
        for state, (a, b) in windows.items():
            if a <= addr <= b:
                offset = indices.index(addr) if indices else (addr - a) // stride
                label = f"{name}[{offset}]"
                if state is not None:
                    label += f" in state {state}"
                yield {
                    "link": "allocation",
                    "c": name,
                    "offset": offset,
                    "text": f"{label} at {hx(addr)}",
                }, label


class Why:
    """The chain of one query over a snapshot (:class:`stages.Snapshot`)."""

    def __init__(self, snap):
        self.snap = snap
        self.info = snap.info
        self.origins = Origins(snap)
        self.needs = []
        if self.origins.needs:
            self.needs.append(self.origins.needs)

    @cached_property
    def constructs(self):
        """The lift's construct records."""
        got = self.snap.constructs
        if got is None and "source_maps" not in self.info:
            self.needs.append("construct records or a C source map")
        return got or []

    @cached_property
    def _semantic(self):
        """Certified memory evidence from the original song runs."""
        return self.snap.json(memorysites.sidecar(pathlib.Path(stages.C)), {})

    @cached_property
    def because(self):
        """deity-informant-memory's ``because`` record of each address of the snapshot."""
        got = self.snap.json(stages.BECAUSE)
        if got is None:
            self.needs.append("deity-informant-memory 0.1.0 because records")
        return (got or {}).get("records", {})

    @cached_property
    def functions(self):
        """``{C function: record}`` of the lift's provenance."""
        return self.info.get("provenance", {}).get("functions", {})

    def facts(self, keys, role=None):
        """The fact links of `keys` (``[(kind, key)]``), each once, ascending."""
        return [self.origins.record(k, key, role) for k, key in sorted(set(keys))]

    def _span(self, interval, name=None):
        """Group accessed bytes by instruction, preserving every fact and its origin."""
        start, stop, step = interval
        rows = self.origins.access_range(start, stop, step)
        chain, facts = [], []
        for row in rows:
            if name:
                keep = {
                    a
                    for a in row["addresses"]
                    if emitmetrics.contains(self.info, name, a)
                }
                if not keep:
                    continue
                row = dict(
                    row,
                    addresses=sorted(keep),
                    keys=[key for key in row["keys"] if key[1][2] in keep],
                    dispatch=[d for d in row["dispatch"] if d["addr"] in keep],
                )
            action = "stores" if row["store"] else "loads"
            n = len(row["addresses"])
            text = f'{hx(row["pc"])} {action} {n} distinct bytes'
            chain.append(
                {
                    "link": "access_range",
                    "pc": row["pc"],
                    "store": row["store"],
                    "addresses": row["addresses"],
                    "dispatch": row["dispatch"],
                    "text": text,
                }
            )
            facts.extend(self.facts(row["keys"]))
        what = f"[{hx(start)}, {hx(stop)}) step {step}, {len(chain)} access groups"
        return what, chain, facts, facts

    def memory(self, addr):
        """The links of deity-informant-memory's record of `addr`: its class and object, each
        mirror."""
        rec = self.because.get(str(addr))
        if rec is None:
            return None, []
        obj = rec["object"]
        where = "no object" if obj is None else f"object {hx(obj[0])}-{hx(obj[1] - 1)}"
        text = (
            f"memory {hx(addr)}: class {rec['class']}"
            + (f" ({rec['why']})" if rec["why"] else "")
            + f", kind {rec['kind']}, {where}"
        )
        links = [{"link": "memory", **rec, "text": text}]
        for m in rec["mirror"]:
            links.append(
                {
                    "link": "mirror",
                    **m,
                    "text": f"mirror: store {hx(m['pc'])} of {hxs(m['bytes'])} seen by the "
                    f"view read {hx(m['load'])} from {hx(m['base'])}",
                }
            )
        return rec, links

    def stride(self, addr):
        """Follow one layout field through the lift, including the other elements."""
        for bases, offsets in self.snap.json(stages.CELLS, {}).get("structs", ()):
            fields = set(offsets)
            for base in bases:
                offset = addr - base
                if offset in fields:
                    return self._field([start + offset for start in bases])
        raise Bad(f"{hx(addr)}: no record field in the memory model")

    def _field(self, members):
        """The storage and access evidence for a group of corresponding bytes."""
        steps = {b - a for a, b in zip(members, members[1:])}
        stride = steps.pop() if len(steps) == 1 else None
        prov = self.info.get("provenance", {})
        names = {a: n for n, a in self.info.get("state", {}).get("vars", {}).items()}
        reasons = prov.get("field_reasons", {})
        chain = []
        for a in members:
            storage = names.get(a) or reasons.get(str(a), "no lifted variable")
            chain.append(
                {
                    "link": "field",
                    "addr": a,
                    "variable": names.get(a),
                    "reason": reasons.get(str(a)),
                    "stride": stride,
                    "text": f"field {hx(a)}: {storage}",
                }
            )
        arrays = {names[a].split("[")[0] for a in members if a in names}
        for pair in prov.get("signed_words", ()):
            if arrays.intersection(pair.values()):
                chain.append(
                    {
                        "link": "word",
                        **pair,
                        "text": f"signed byte into word: low {pair['low']}, high {pair['high']}",
                    }
                )
        facts = self.facts(k for a in members for k in self.origins.accesses(a))
        step = f"stride {stride}" if stride is not None else "no uniform stride"
        return f"{hxs(members)}: {step}", chain, facts, facts

    def addr(self, addr):
        """Why the byte at `addr` is a variable, a constant or a table's."""
        recs = [r for r in self.constructs if addr in r["addrs"]]
        var = next((r for r in recs if r["construct"] == "variable"), None)
        rec, links = self.memory(addr)
        for view in self.info.get("provenance", {}).get("shared_views", ()):
            if addr in (view["base"], view["anchor"]):
                links.append(
                    {
                        "link": "view",
                        **view,
                        "text": f"{hx(view['base'])} uses {view['name']} at {hx(view['anchor'])}"
                        f" with offset {view['base'] - view['anchor']}",
                    }
                )
        region = next(
            (r for r in self.info.get("regions", ()) if r[0] <= addr < r[0] + r[1]),
            None,
        )
        if addr in self.info.get("fixed", ()):
            what = "constant" + (f" {var['c']}" if var else "")
        elif var is not None:
            what = f"variable {var['c']}"
        elif region is not None:
            what = f"a byte of region {hx(region[0])}-{hx(region[0] + region[1] - 1)}"
        else:
            what = "unknown" if rec is None else f"{rec['class']} ({rec['kind']})"
        if addr in self.info.get("provenance", {}).get("cells", ()):
            what += ", a code cell"
        keys = [k for r in recs for k in fact_keys(r)]
        keys += triage.by_keys(rec["by"]) if rec else []
        keys += self.origins.accesses(addr)
        chain = [construct_link(r) for r in recs] + links
        if found := list(allocations(self.info, addr)):
            what = ", ".join(label for _, label in found)
            chain.extend(link for link, _ in found)
        chain += self.origins.table_links(addr)
        chain += memorysites.at_address(self._semantic, addr)
        varied = self.origins.varied(addr)
        chain += [varied] if varied else []
        facts = self.facts(keys)
        stores = [f for f in facts if f["kind"] == "access" and f["element"]["store"]]
        if not facts:
            none = f"no certified or synthetic access takes {hx(addr)}"
            chain.append({"link": "unaccessed", "addr": addr, "text": none})
        return f"{hx(addr)} is {what}", chain, facts, stores or facts

    def end(self, addr):
        """Why the object holding `addr` ends where it does."""
        rec, _ = self.memory(addr)
        if rec is None or rec["end"] is None:
            raise Bad(f"{hx(addr)}: no object of the layout holds it")
        end, obj = rec["end"], rec["object"]
        chain = [
            {
                "link": "end",
                **end,
                "object": obj,
                "text": f"object {hx(obj[0])}-{hx(obj[1] - 1)} ends by {end.get('kind')} "
                f"at {hx(end['at'])}: {end.get('detail', '')}",
            }
        ]
        entry = rec["entry"]
        if entry is not None:
            text = f"overrun entry {hx(entry['lo'])}-{hx(entry['hi'])}: {entry['kind']}"
            chain.append({"link": "entry", **entry, "text": text})
        facts = self.facts(triage.by_keys(end["by"], top=True), "end")
        return (
            f"{hx(obj[0])}-{hx(obj[1] - 1)} ends at {hx(obj[1])}",
            chain,
            facts,
            facts,
        )

    def construct_chain(self, recs, more):
        """Link constructs and the synthetic outcomes of their edges."""
        chain = [*more, *(construct_link(r) for r in recs)]
        for r in recs:
            side = self.origins.side(*r["edge"]) if r.get("edge") else None
            chain += [side] if side else []
        return chain

    def evidence_keys(self, recs):
        """Include stores the join omitted at a deoptimization site."""
        for rec in recs:
            yield from fact_keys(rec)
            if rec["construct"] == "deopt":
                for pc in rec["pcs"]:
                    for addr in self.origins.left_out.get(str(pc), ()):
                        yield "access", (pc, True, addr)

    def of_constructs(self, what, recs, more=()):
        """The answer over construct records `recs` and links `more`: their facts, and for a
        deopt synth's outcome of its side."""
        chain = self.construct_chain(recs, more)
        facts = self.facts(self.evidence_keys(recs))
        return what, chain, facts, facts

    def function_link(self, name):
        """The link of C function `name` of the lift's provenance."""
        f = self.functions[name]
        return {
            "link": "function",
            "function": name,
            "entry": f.get("entry"),
            "pcs": f.get("pcs", []),
            "copies": f.get("copies", []),
            "text": f"function {name}: entry {hx(f['entry'])}, {len(f.get('pcs', ()))} "
            f"instructions, copies {hxs(f.get('copies', ())) or '-'}",
        }

    @cached_property
    def _base_groups(self):
        """Song reads with one displacement per site and identical sets of bases."""
        sites = defaultdict(lambda: defaultdict(set))
        song = self.snap.json(stages.FACTS, {}).get("song", {})
        for pc, store, slot, base, offset in song.get("base", ()):
            if not store:
                sites[pc, slot][offset].add(base)
        groups = defaultdict(list)
        for (pc, slot), offsets in sites.items():
            if len(offsets) == 1:
                offset, bases = next(iter(offsets.items()))
                if len(bases) > 1:
                    groups[frozenset(bases)].append((offset, pc, slot))
        links = defaultdict(list)
        for bases, reads in groups.items():
            if len({offset for offset, _, _ in reads}) < 2:
                continue
            starts = sorted(bases)
            steps = {b - a for a, b in zip(starts, starts[1:])}
            stride = steps.pop() if len(steps) == 1 else None
            spacing = f"stride {stride}" if stride else "variable spacing"
            reads.sort()
            shown = ", ".join(f"{hx(at)} +{d}" for d, at, _ in reads[:SHOWN])
            if len(reads) > SHOWN:
                shown += f", ... and {len(reads) - SHOWN} more"
            link = {
                "link": "base_group",
                "bases": starts,
                "reads": reads,
                "stride": stride,
                "text": f"{len(starts)} shared song bases ({spacing}): {shown}",
            }
            for at in {at for _, at, _ in reads}:
                links[at].append(link)
        return links

    def pc(self, pc):
        """Why the instruction at `pc` is the C it is."""
        recs = [
            r for r in self.constructs if pc in r["pcs"] or pc in (r.get("edge") or ())
        ]
        named = {r.get("function") for r in recs}
        more = [
            self.function_link(n)
            for n, f in self.functions.items()
            if pc in f.get("pcs", ()) or pc == f.get("entry") or n in named
        ]
        chain = self.construct_chain(recs, more)
        shown = {tuple(x["side"]) for x in chain if x["link"] == "side"}
        chain += [x for x in self.origins.sides_at(pc) if tuple(x["side"]) not in shown]
        chain.extend(self._base_groups.get(pc, ()))
        links, stores = self.transfer(pc)
        chain += links
        keys = [k for k in self.evidence_keys(recs) if k[1][0] == pc]
        keys.extend(
            ("access", key)
            for entries in self.origins.access.values()
            for key in entries
            if key[0] == pc
        )
        facts = self.facts([("executed", (pc,)), *keys])
        return hx(pc), chain, facts + self.facts(stores, "operand"), facts

    def index_ranges(self, dispatch):
        """The links of the index range deity-informant-memory's layout bounds each load of a
        dispatch
        table to, with the guards it gives, and whether the table's entries exceed it.
        """
        ranges = {
            r["pc"]: r
            for r in self.snap.json(stages.LAYOUT, {}).get("ranges", ())
            if not r["store"]
        }
        links = []
        for load in dispatch["loads"]:
            r = ranges.get(load[0])
            if r is None:
                continue
            beyond = [e for e in dispatch["entries"] if not r["lo"] <= e <= r["hi"]]
            text = (
                f"index of {hx(load[0])}: {r['lo']}-{r['hi']}"
                + (f" ({'; '.join(r['why'])})" if r["why"] else "")
                + (
                    f"; entries outside it: {' '.join(map(str, beyond))}"
                    if beyond
                    else ""
                )
            )
            links.append({"link": "index", **r, "beyond": beyond, "text": text})
        return links

    def transfer(self, pc):
        """The links of the instruction at `pc` as a transfer: the targets the lift gives a
        patched one, and each operand byte play or synth stores with the
        stores that write it; and those stores' fact keys."""
        links, keys = [], []
        for d in self.origins.dispatch:
            if d["pc"] != pc:
                continue
            tables = ", ".join(
                f"{hx(start)}-{hx(end - 1)} at {hx(load)}"
                for load, _, start, end in d["loads"]
            )
            text = (
                f"dispatch {hx(pc)}: operands {hxs(d['operands'])} from {tables}, "
                f"targets {hxs(d['targets'])}"
            )
            links.append({"link": "dispatch", **d, "text": text})
            links += self.index_ranges(d)
        targets = self.info.get("jumps", {}).get(str(pc))
        if targets is not None:
            text = f"patched transfer {hx(pc)}: lifted targets {hxs(targets)}"
            links.append(
                {"link": "transfer", "pc": pc, "targets": targets, "text": text}
            )
        marked = self.info.get("provenance", {}).get("cells", ())
        for at, stored in self.origins.operands(pc, marked):
            rec = self.because.get(str(at))
            kind = "" if rec is None else f" {rec['class']} ({rec['kind']})"
            by = ", ".join(hx(k[0]) for k in stored) or "none"
            text = f"operand {hx(at)}{kind}: stored by {by}"
            links.append(
                {"link": "operand", "addr": at, "stores": stored, "text": text}
            )
            varied = self.origins.varied(at)
            links += [varied] if varied else []
            keys += [("access", k) for k in stored]
        return links, keys

    def _load(self, position):
        """The exact table read at a one-based source position."""
        line, column = position
        records = [
            r
            for r in self.constructs
            if r["construct"] == "table-read"
            and line in r["lines"]
            and r["column"] == column
        ]
        if not records:
            for key, pc in memorysites.mapped_reads(
                self.snap.text(stages.C), self.info, self._semantic
            ):
                if key[:2] == position:
                    facts = self.facts([("executed", (pc,))])
                    return (
                        f"load at {line}:{column}",
                        memorysites.links(self._semantic, [pc]),
                        facts,
                        facts,
                    )
            raise Bad(f"no table read at {line}:{column}")
        pcs = {pc for r in records for pc in r["pcs"]}
        return self.of_constructs(
            f"load at {line}:{column}", records, memorysites.links(self._semantic, pcs)
        )

    def line(self, line):
        """Why line `line` of the C holds the constructs it does."""
        recs = [r for r in self.constructs if line in r["lines"]]
        got = emitmetrics.spans(self.snap.text(stages.C))
        more = [
            self.function_link(own)
            for n, (a, b) in got.items()
            if a <= line <= b and (own := owner(self.functions, n))
        ]
        source = self.info.get("source_maps", {})
        pcs = sorted(
            emitmetrics.origins(source.get("None", source.get(None, {}))).get(line, ())
        )
        if pcs and not recs:
            more.append(
                {
                    "link": "source_map",
                    "line": line,
                    "pcs": pcs,
                    "text": f"mapped instructions {hxs(pcs)}",
                }
            )
            facts = self.facts(("executed", (pc,)) for pc in pcs)
            return f"line {line}", more, facts, facts
        if not recs and not more:
            raise Bad(f"line {line}: no mapped instruction or lifted function")
        return self.of_constructs(f"line {line}", recs, more)

    def name(self, name):
        """Why the C variable, trap or function `name` is there."""
        if name in self.info.get("memory", {}):
            lo, hi = self.info["memory"][name]
            what, chain, facts, direct = self._span(
                (lo, hi + 1, self.info.get("strides", {}).get(name, 1)), name
            )
            return f"{name} {what}", chain, facts, direct
        recs = [r for r in self.constructs if name in (r["c"], r["c"].split("[")[0])]
        own = owner(self.functions, name)
        more = [] if own is None else [self.function_link(own)]
        for row in self.info.get("provenance", {}).get("indices", ()):
            if row["function"] == name:
                offsets = ", ".join(map(str, row["inputs"]))
                raw = ", byte offset retained" if row["raw"] else ""
                more.append(
                    {
                        "link": "index_parameter",
                        **row,
                        "text": f"{name} argument {row['parameter'] + 1}: {row['index']}"
                        f" from offsets {offsets} divided by {row['stride']}{raw}",
                    }
                )
        if not recs and not more:
            raise Bad(f"{name}: no construct or function of the lift")
        return self.of_constructs(name, recs, more)

    def fold(self, pc):
        """Why the copies entered at `pc` folded or stayed apart."""
        classes = self.info.get("provenance", {}).get("classes")
        if classes is None:
            self.needs.append("deity-informant 0.83.0 fold records")
        recs = [r for r in classes or () if pc in r["class"]]
        if not recs:
            raise Bad(f"{hx(pc)}: no set of copies has that entry")
        chain, facts = [], []
        for r in recs:
            state = (
                f"folded as {r['function']}" if r["folded"] else f"apart, {r['why']}"
            )
            text = f"copies {hxs(r['class'])}: {state}"
            chain.append({"link": "fold", **r, "text": text})
            for c in r["copies"]:
                facts += [self.fold_fact(c["entry"], f) for f in c["facts"]]
        facts = list({f["text"]: f for f in facts}.values())
        return f"copies of {hx(pc)}", chain, facts, facts

    def fold_fact(self, entry, fact):
        """The fact link of one element a copy has and a sibling lacks."""
        el, kind = fact["element"], fact["kind"]
        if kind == "side":
            side = "->".join(hx(a) for a in el["side"])
            run = ""
            if fact.get("source") is not None:
                run = f" (state {fact['source']}, call {fact['call']})"
            return {
                "link": "fact",
                "role": f"copy {hx(entry)}",
                **fact,
                "text": f"copy {hx(entry)} side {side} {el.get('outcome')}: "
                f"{fact['origin']}{run}",
            }
        key = (el["pc"],) if kind == "executed" else tuple(el["edge"])
        got = self.origins.record(kind, key, f"copy {hx(entry)}")
        if got["origin"] == "none":
            got["origin"] = fact["origin"]
        got["text"] = f"copy {hx(entry)} only: {got['text']}"
        return got

    def answer(self, query):
        """The record of `query`: what it is, the chain, the facts and the origin kind the
        chain ends in."""
        form, value = parse(query)
        what, chain, facts, deciding = getattr(self, form)(value)
        return {
            "query": query,
            "is": what,
            "chain": [*chain, *facts],
            "origin": triage.strongest(f["origin"] for f in deciding),
            "scope": self.origins.scope,
            "needs": sorted(set(self.needs)),
        }


def report(rec):
    """The lines of answer `rec`: what it is, a line per link, the origin."""
    facts = [x for x in rec["chain"] if x["link"] == "fact"]
    rest = [x["text"] for x in rec["chain"] if x["link"] != "fact"]
    shown = [f["text"] for f in facts[:SHOWN]]
    if len(facts) > SHOWN:
        shown.append(f"... and {len(facts) - SHOWN} more facts (--json lists them)")
    needs = [f"needs {n}" for n in rec["needs"]]
    scope = f"scope {runscope.spell(rec['scope'])}"
    return [rec["is"], *rest, *shown, f"origin {rec['origin']}", scope, *needs]


def main(argv=None):
    """Answer the command line's query; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("dir", type=pathlib.Path, help="a snapshot of sidlifter/stages.py")
    p.add_argument(
        "query",
        help="ADDR, addr:ADDR, range:START:STOP[:STEP], end:ADDR, pc:PC, line:N, load:N:COLUMN, "
        "fold:ENTRY, name:NAME",
    )
    p.add_argument("--json", action="store_true", help="print the record as JSON")
    p.add_argument("--expect", choices=KINDS, help="exit 1 unless the chain ends in it")
    args = p.parse_args(argv)
    try:
        rec = Why(stages.Snapshot(args.dir)).answer(args.query)
    except Bad as e:
        print(f"why.py: {e}", file=sys.stderr)
        return 2
    if args.expect:
        rec["expected"] = args.expect
    print(json.dumps(rec) if args.json else "\n".join(report(rec)))
    return int(bool(args.expect) and rec["origin"] != args.expect)


if __name__ == "__main__":
    sys.exit(main())
