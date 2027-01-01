#!/usr/bin/env python3
"""Ground-truth tables of the curated tunes, and table extents scored against them.

``build TUNE...`` writes ``tunes/<tune>/tables.json`` from the tune's own source in
``sidlifter/gtruth.py``'s region schema; ``score TUNE...`` prints deity-informant's verdicts;
``export TUNE...`` writes the truth as deity-informant's declared layout (``out/declared``).
"""

import argparse
import json
import pathlib
import sys

from deity_informant_memory.extents import Declared, label as site_label
from tqdm import tqdm

from sidlifter.constructs import ROOT, load
from sidlifter import tablesources
from sidlifter.gtruth import mark_targets, parallel, segments
from sidlifter.tablesources import halves
from sidlifter.vtools import sid_body

#: The source reader of each tune's truth: ``acme`` here, the others ``tablesources``'.
SOURCES = {
    "commando": "acme",
    "automatas": "pydefmon",
    "incoherent": "pygoattracker",
    "emomyst": "pysidwizard",
    "ghouls": "follin",
}


def truth_path(tune):
    """The committed truth of ``tune``."""
    return ROOT / "tunes" / tune / "tables.json"


def _word(text):
    """Whether ``text`` is an ACME name."""
    return text.replace("_", "0").isalnum()


def _assignment(line):
    """``(name, value)`` of an ACME ``name = value`` line, else None."""
    name, equals, value = line.partition("=")
    name, value = name.strip(), value.strip()
    return (name, value) if equals and value and _word(name) else None


def acme_labels(path):
    """``{name: address}`` of an ACME ``-l`` label file."""
    out = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        name, value = _assignment(line) or ("", "")
        if value.startswith("$"):
            out[name] = int(value.split()[0][1:], 16)
    return out


def _eval(expr, labels):
    """The value of an ACME expression of numbers, names, ``|``, ``&``, ``+`` and ``-``."""

    def atom(t):
        if t.startswith("$"):
            return int(t[1:], 16)
        if t.startswith("%"):
            return int(t[1:], 2)
        return int(t) if t.isdigit() else labels[t]

    for op in "|&+-":
        expr = expr.replace(op, f" {op} ")
    first, *rest = expr.split()
    v = atom(first)
    for op, t in zip(rest[::2], rest[1::2], strict=True):
        w = atom(t)
        v = {"|": v | w, "&": v & w, "+": v + w, "-": v - w}[op]
    return v


def _value(tok, labels):
    """``(byte, role, target)`` of an ACME byte operand ``tok``."""
    tok = tok.strip()
    if tok[0] in "<>":
        t = _eval(tok[1:], labels)
        lo = tok[0] == "<"
        return (t & 0xFF if lo else t >> 8), ("lo" if lo else "hi"), t
    return _eval(tok, labels) & 0xFF, "const", None


def _directive(kind, args, labels):
    """``(size, [(value, role, target)])`` of one ``!h``/``!by``/``!wo`` directive."""
    if kind == "!h":
        return 1, [(int(b, 16), "const", None) for b in args.split()]
    if kind == "!by":
        return 1, [_value(t, labels) for t in args.split(",")]
    return 2, [(_eval(t, labels), "const", None) for t in args.split(",")]


def _source(lines):
    """ACME ``lines`` with ``name = value`` constants as ``{name: value}`` and each ``+MACRO``
    call replaced by its ``!macro`` body, the macro's parameters substituted."""
    consts, macros, out, i = {}, {}, [], 0
    while i < len(lines):
        line = lines[i].split(";")[0].rstrip()
        label, plus, call = (part.strip() for part in line.partition("+"))
        name, *args = call.split(None, 1)[:2] or [""]
        if line.split()[:1] == ["!macro"]:
            _, name, params = line.split(None, 2)
            body = []
            i += 1
            while lines[i].strip() != "}":
                body.append(lines[i].split(";")[0])
                i += 1
            params = params.partition("{")[0].split(",")
            macros[name] = ([a.strip() for a in params], body)
        elif plus and args and name in macros and (not label or _word(label)):
            params, body = macros[name]
            args = [a.strip() for a in args[0].split(",")]
            for j, b in enumerate(body):
                for p, a in zip(params, args):
                    b = b.replace(p, a)
                out.append((label if j == 0 else "") + " " + b.strip())
        else:
            name, value = _assignment(line) or ("", "*")
            if not value.startswith("*"):
                consts[name] = value
            out.append(line)
        i += 1
    return out, consts


def _symbols(labels, consts):
    """``labels`` with each constant of ``consts`` that evaluates from them and earlier ones."""
    syms = dict(labels)
    for n, e in consts.items():
        try:
            syms.setdefault(n, _eval(e, syms))
        except (KeyError, ValueError):
            pass
    return syms


def acme_data(asm, labels, first):
    """Data elements ``(addr, size, role, target, labels, value)`` of ACME source ``asm`` from
    the ``first = *`` line on, and ``{name: (address, offset)}`` of its ``name = * + k`` views;
    every label's address is checked against ``labels``."""
    lines, consts = _source(pathlib.Path(asm).read_text(encoding="utf-8").splitlines())
    syms = _symbols(labels, consts)
    assigned = map(_assignment, lines)
    start = next(
        i for i, a in enumerate(assigned) if a and (a[0], a[1][0]) == (first, "*")
    )
    return _scan(lines[start:], labels, syms, labels[first])


def _data(line):
    """``(label, directive, arguments)`` of a data line, else None."""
    label, _, rest = line.partition("!")
    label = label.strip()
    directive, *args = rest.split(None, 1) or [""]
    known = directive in ("h", "by", "wo") and args and (not label or _word(label))
    return (label, f"!{directive}", args[0]) if known else None


def _scan(lines, labels, syms, pc):
    """``(elements, views)`` of data ``lines`` assembled from ``pc``; see ``acme_data``."""
    els, views, pending = [], {}, []
    for raw in lines:
        line = raw.split(";")[0].strip()
        view, value = _assignment(line) or ("", "")
        if value.startswith("*"):
            past = int(value[1:].strip().removeprefix("+") or 0)
            views[view] = (pc + past, past)
            continue
        data = _data(line)
        if not data:
            if line in labels:
                pending.append(line)
            continue
        names, pending = pending + [data[0]] * bool(data[0]), []
        for n in names:
            if labels[n] != pc:
                raise ValueError(f"{n} at ${pc:04X}, label file ${labels[n]:04X}")
        size, vals = _directive(*data[1:], syms)
        for v, role, target in vals:
            els.append((pc, size, role, target, names, v))
            names = []
            pc += size
    return els, views


def _segments(els, views):
    """Elements split at labels and offset-0 views: ``[(labels, [elements])]``."""
    sym = {n: (e[0], True) for e in els for n in e[4]}
    sym |= {n: (a, True) for n, (a, off) in views.items() if off == 0}
    return segments(els, sym)


def _region(labels, els, views):
    """A segment's region: ``records`` where views name its offsets 1..k-1, ``words``,
    ``addr_lo``/``addr_hi``, else ``bytes``."""
    addr, size = els[0][0], sum(e[1] for e in els)
    inner = sorted(
        (off, n) for n, (a, off) in views.items() if off > 0 and a - off == addr
    )
    roles = {e[2] for e in els}
    r = {"labels": labels, "addr": addr, "size": size}
    if inner and all(e[1] == 1 for e in els):
        k = inner[-1][0] + 1
        fields = [{"labels": labels, "offset": 0}]
        fields += [{"labels": [n], "offset": off} for off, n in inner]
        return r | {
            "kind": "records",
            "stride": k,
            "count": size // k,
            "fields": fields,
        }
    n = len(els) // 2
    if (
        len(els) == 2 * n > 0
        and [e[2] for e in els] == ["lo"] * n + ["hi"] * n
        and [e[3] for e in els[:n]] == [e[3] for e in els[n:]]
    ):
        targets = [e[3] for e in els[:n]]
        return (
            r
            | {"kind": "addr_table", "size": n, "count": n}
            | {"hi": addr + n, "hi_labels": labels}
            | {"targets": targets}
        )
    if roles in ({"lo"}, {"hi"}):
        k = "addr_lo" if roles == {"lo"} else "addr_hi"
        return r | {"kind": k, "count": len(els), "targets": [e[3] for e in els]}
    if any(e[1] == 2 for e in els):
        return r | {"kind": "words", "count": len(els), "views": [n for _, n in inner]}
    return r | {"kind": "bytes", "count": len(els)}


def _pair(regions):
    """Each ``addr_lo`` followed by an ``addr_hi`` of equal targets as one ``addr_table``."""
    out, i = [], 0
    while i < len(regions):
        r, nxt = regions[i], regions[i + 1] if i + 1 < len(regions) else None
        if r["kind"] == "addr_lo" and nxt and nxt["kind"] == "addr_hi":
            if nxt["targets"] == r["targets"]:
                out.append(
                    r
                    | {
                        "kind": "addr_table",
                        "hi": nxt["addr"],
                        "hi_labels": nxt["labels"],
                    }
                )
                i += 2
                continue
        out.append(r)
        i += 1
    return out


def acme_truth(asm, labels_file, sid, first):
    """The truth record of a tune ACME assembled from ``asm``, its data from label ``first``."""
    labels = acme_labels(labels_file)
    els, views = acme_data(asm, labels, first)
    regions = _pair([_region(n, e, views) for n, e in _segments(els, views)])
    mark_targets(regions)
    base, _, body = sid_body(pathlib.Path(sid).read_bytes())
    bad = [
        a + j
        for a, size, *_, v in els
        for j, b in enumerate(v.to_bytes(size, "little"))
        if not 0 <= a + j - base < len(body) or body[a + j - base] != b
    ]
    return {
        "source": pathlib.Path(asm).name,
        "load": base,
        "size": len(body),
        "regions": regions + parallel(regions),
        "mismatches": bad,
    }


def build(tune):
    """The truth record of ``tune`` from its source."""
    if tune not in SOURCES:
        raise SystemExit(f"{tune}: no source reader")
    if SOURCES[tune] != "acme":
        return tablesources.build(SOURCES[tune], ROOT / load(tune)["psid"])
    b = ROOT / "tunes" / tune / "build"
    asm = ROOT / "fixtures" / "Hubbard_Rob_Commando.asm"
    return acme_truth(asm, b / "ref.labels", b / "ref.sid", "freqsl")


def spans(truth):
    """``[(start, end, region)]`` of the truth's tables, an ``addr_table`` as its two halves."""
    out = [
        (s, e, r)
        for r in truth["regions"]
        if r["kind"] != "parallel"
        for s, e in halves(r)
    ]
    return sorted(out, key=lambda s: s[0])


def region_at(truth, addr):
    """``(start, end, region)`` of the truth table holding ``addr``, or None."""
    return next(((s, e, r) for s, e, r in spans(truth) if s <= addr < e), None)


def home_at(truth, base, addrs=()):
    """``(start, end, region)`` of the extent a site based at ``base`` that reads ``addrs``
    indexes: the table holding its lowest access (else its base), or the narrowest view of it
    holding the base (else that access)."""
    low = min(addrs, default=base)
    home = region_at(truth, low) or region_at(truth, base)
    if home is None:
        return None
    at = base if home[0] <= base < home[1] else low
    views = [
        (v["addr"], v["addr"] + v["size"], v)
        for v in home[2].get("views", [])
        if isinstance(v, dict) and v["addr"] <= at < v["addr"] + v["size"]
    ]
    return min(views, key=lambda v: v[1] - v[0], default=home)


def reach(lay, key):
    """The addresses site ``key`` of layout ``lay`` accesses (deity-informant's own, which every
    layout's sites share)."""
    return Declared.addresses(lay, key)


def verdict(s, e, over):
    """How the objects ``over`` holding table ``[s, e)`` differ from it."""
    if not over:
        return "missing"
    if len(over) > 1:
        return "split"
    a, b = over[0]
    if (a, b) == (s, e):
        return "exact"
    if a < s and b > e:
        return "merged"
    if a != s:
        return "early" if a < s else "late"
    return "short" if b < e else "long"


def verdicts(truth, lay):
    """``{table start: verdict}`` of each truth table play's indexed sites index (the table
    holding a site's lowest access): ``exact`` where one object spans exactly it, else
    ``missing``/``split``/``merged``/``early``/``late``/``short``/``long``."""
    objs = [(o["start"], o["end"]) for o in lay.objects]
    reached = set()
    for k in lay.site:
        addrs = reach(lay, k)
        home = region_at(truth, min(addrs, default=lay.site[k]["base"]))
        if home is not None:
            reached.update(a for a in addrs if home[0] <= a < home[1])
    return {
        s: verdict(s, e, [(a, b) for a, b in objs if a < e and b > s])
        for s, e, _ in spans(truth)
        if any(s <= a < e for a in reached)
    }


#: The overrun entry kinds (deity-informant-memory's ``extents.ENTRIES``) a byte of a truth table
# may
#: have: song data, or a variable where play writes it (not every source marks its state).
ALLOWED = {"table": {"data", "variable"}}


def true_kind(truth, addr):
    """The kind the truth gives the byte at ``addr``: ``table`` in a table, None outside every
    table (code, or bytes the truth does not name)."""
    return None if region_at(truth, addr) is None else "table"


def reported(lay):
    """``(past, reach, kinds)`` of layout ``lay``'s overruns: per site ``(pc, store)`` the
    addresses past its object and its reach (exclusive), and per address its overrun entry's
    kind."""
    past, reaches, kinds = {}, {}, {}
    for o in lay.objects:
        for lo, hi, k in o.get("entries", []):
            kinds.update(dict.fromkeys(range(lo, hi + 1), k))
        for r in o["overruns"]:
            past.setdefault((r.pc, r.store), set()).update(r.past)
            reaches[(r.pc, r.store)] = r.reach
    return past, reaches, kinds


def misread(truth, out, reach_, kinds):
    """How a read past its true table to ``out`` that reaches ``reach_`` (exclusive) differs
    from the truth: ``["reach", reported last, true last]`` where it falls short, and
    ``["kind", address, reported, true]`` per entry whose kind the truth contradicts."""
    bad = [["reach", reach_ - 1, max(out)]] if reach_ <= max(out) else []
    for a in sorted(out):
        want, got = true_kind(truth, a), kinds.get(a)
        if None not in (want, got) and got not in ALLOWED[want]:
            bad.append(["kind", a, got, want])
    return bad


def overruns(truth, lay, label):
    """``(false, missed, wrong)`` ``[site, base, ...]``: overruns of ``lay`` inside their site's
    true table (``home_at``) and reads past it ``lay`` reports none for (each with its
    addresses), and reads past it that :func:`misread` (each with how); a site inside one of
    the truth's ``blocks`` is a block access, not an indexed one."""
    told, reaches, kinds = reported(lay)
    false, missed, wrong = [], [], []
    for key in sorted(lay.site):
        base, addrs = lay.site[key]["base"], reach(lay, key)
        home = home_at(truth, base, addrs)
        if home is None or any(
            all(b["addr"] <= a < b["addr"] + b["size"] for a in addrs)
            for b in truth.get("blocks", [])
        ):
            continue
        out = {a for a in addrs if not home[0] <= a < home[1]}
        past = told.get(key, set())
        if past - out:
            false.append([label(*key), base, sorted(past - out)])
        if out - past:
            missed.append([label(*key), base, sorted(out - past)])
        if out and not key[1] and key in reaches:
            how = misread(truth, out, reaches[key], kinds)
            wrong += [[label(*key), base, w] for w in how]
    return false, missed, wrong


def tune_layout(tune):
    """deity-informant's table extents of ``tune``'s lift from every song's start state, as
    ``transliterate`` lifts it, proved by play's certified run facts: each site's extent the
    code's range where it bounds the index, the runs' reach where that is shorter."""
    # pylint: disable=import-outside-toplevel
    from deity_informant import cgen
    from sidlifter.c64host.cgen import ENTRIES, SENSITIVE
    from sidlifter.c64host import MODEL

    from sidlifter import transliterate
    from sidlifter.sidtrace import boot_ram, default_song, psid_parts

    psid = (ROOT / load(tune)["psid"]).read_bytes()
    start, _, play, image = psid_parts(psid)
    states = transliterate.song_states(psid)
    first = default_song(psid)
    states.sort(key=lambda s: s.label != first)
    p, _ = cgen.lift(
        boot_ram(psid),
        [(play, ENTRIES[1])],
        transliterate.VOLATILE,
        iterator=True,
        loaded=(start, start + len(image)),
        sensitive=SENSITIVE,
        states=states,
        prologue=ENTRIES[0],
        devices=MODEL,
        proof=transliterate.play_facts(
            states, play, transliterate.play_scope(states, psid)
        ),
    )
    return p.extents


def score(tune):
    """Print ``tune``'s table verdicts and overrun disagreements against its truth."""

    truth = json.loads(truth_path(tune).read_text(encoding="utf-8"))
    lay = tune_layout(tune)
    for s, v in sorted(verdicts(truth, lay).items()):
        r = region_at(truth, s)[2]
        print(f"{tune} ${s:04X} {r['kind']} {'/'.join(r['labels'])}: {v}")
    false, missed, wrong = overruns(truth, lay, site_label)
    for site, base, past in false:
        print(f"{tune} {site} base ${base:04X}: overrun inside its table {past}")
    for site, base, past in missed:
        print(f"{tune} {site} base ${base:04X}: unreported read past its table {past}")
    for site, base, (what, *got) in wrong:
        if what == "reach":
            print(
                f"{tune} {site} base ${base:04X}: reach ${got[0]:04X}, true ${got[1]:04X}"
            )
        else:
            print(
                f"{tune} {site} base ${base:04X}: ${got[0]:04X} {got[1]}, true {got[2]}"
            )


def _name(labels):
    """A region's or view's name of its ``labels``."""
    return "/".join(str(x) for x in labels)


def stride(region):
    """The record stride of a truth table: a record's, a word's, else one byte."""
    return region.get("stride") or (2 if region.get("kind") == "words" else 1)


def declared_table(start, end, r, name):
    """deity-informant's declared table ``[start, end)`` of truth region ``r``: its record
    stride and fields, and its views (those with an address)."""
    out = {"start": start, "end": end, "stride": stride(r), "name": name}
    if r.get("fields"):
        out["fields"] = [
            {"offset": f["offset"], "name": _name(f["labels"])} for f in r["fields"]
        ]
    views = [
        v for v in r.get("views", ()) if isinstance(v, dict) and start == r["addr"]
    ]
    if views:
        out["views"] = [
            {
                "start": v["addr"],
                "end": v["addr"] + v["size"],
                "stride": v["size"] // v["count"] if v.get("count") else stride(r),
                "name": _name(v["labels"]),
            }
            for v in views
        ]
    return out


def declared(truth, sites=None):
    """deity-informant's declared layout (its docs/extents.md, *Declared tables*) of
    ``truth``: each table (an ``addr_table`` its two halves) with its stride, fields and
    views, and the truth's ``blocks``; with ``sites`` (``{(pc, store): addresses}``, base
    first) the overruns of the sites reading past their true table (``home_at``) but those
    inside a block."""
    tables = []
    for s, e, r in spans(truth):
        half = ("_hi" if s != r["addr"] else "_lo") if r["kind"] == "addr_table" else ""
        tables.append(declared_table(s, e, r, _name(r["labels"]) + half))
    blocks = [
        {"start": b["addr"], "end": b["addr"] + b["size"]}
        for b in truth.get("blocks", [])
    ]
    out = {"tables": tables, "blocks": blocks}
    if sites is None:
        return out
    out["overruns"] = []
    for (pc, store), (base, *addrs) in sorted(sites.items()):
        home = home_at(truth, base, addrs)
        inside = any(b["start"] <= min(addrs) and max(addrs) < b["end"] for b in blocks)
        if home is not None and not inside and max(addrs) >= home[1]:
            out["overruns"].append({"pc": pc, "store": store, "table": home[0]})
    return out


def export(tune):
    """The declared layout of ``tune``'s truth, its overruns those of play's sites."""
    truth = json.loads(truth_path(tune).read_text(encoding="utf-8"))
    lay = tune_layout(tune)
    return declared(
        truth, {k: (s["base"], *reach(lay, k)) for k, s in lay.site.items()}
    )


#: Where ``export`` writes a tune's declared layout by default.
EXPORTS = ROOT / "out" / "declared"


def main(argv=None):
    """Build truth, score layouts or export the truth as a declared layout."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", choices=("build", "score", "export"))
    ap.add_argument("tunes", nargs="+")
    ap.add_argument("--out", type=pathlib.Path)
    args = ap.parse_args(argv)
    for tune in tqdm(args.tunes, unit="tune", file=sys.stderr):
        if args.cmd == "score":
            score(tune)
            continue
        if args.cmd == "export":
            path = (args.out or EXPORTS) / f"{tune}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            rec = export(tune)
            path.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
            print(
                f"{path}: {len(rec['tables'])} tables, {len(rec['overruns'])} overruns"
            )
            continue
        rec = build(tune)
        path = args.out / f"{tune}.json" if args.out else truth_path(tune)
        path.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
        print(
            f"{tune}: {len(rec['regions'])} regions, {len(rec['mismatches'])} mismatches"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
