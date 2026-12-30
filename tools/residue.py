"""Residue census of generated C: each site where the lift kept the 6502's machine model
instead of the program's meaning, by kind (docs/residue.md).

Detection reads the C's clang AST, the generated header and the original PSID; cgen's `info`
attributes sites to the original's addresses and classifies each trap (`trap_info`).
"""

import argparse
import concurrent.futures
import functools
import importlib.metadata
import json
import multiprocessing
import pathlib
import sys
from collections import Counter
from typing import NamedTuple

import numpy as np
from deity_informant_evidence.coverage import EXEC, WRITE
from deity_informant_6502.isa import OPCODES
from deity_informant_analysis.flow.graph import LEN, instruction_bytes
from jennings.acme import assemble
from wayward_eagle.census import COMPARE
from pypsid import parse_sid_header
from tqdm import tqdm
from vagrant_moses import memmap

import accessors
import cflow
import costs
import csyntax
import emission
import fuzzplayer
from constructs import JSR, OPCODE, ROOT, load, memory
from jennings_handler.playcoverage import coverage
from sidtrace import boot, psid_parts
from procedures import shared_tails
from trapclass import GUARD, trap_class
from transliterate import transliterate

KINDS = tuple(
    "code-as-data unwritten-held hull-gap replayed-init address-dispatch address-value "
    "flags-value deopt implied-guard goto stray-function constant-voice extra-decisions "
    "duplicate-code duplicate-check".split()
)
#: The child holding a statement's condition, by statement kind.
CONDITION = dict.fromkeys(("IfStmt", "WhileStmt", "ConditionalOperator"), 0)
CONDITION.update(DoStmt=1, ForStmt=2)
#: Statements after which control does not reach the next.
TUNES = ("commando", "incoherent", "automatas", "ghouls", "emomyst")
SEEDS = range(3)
FUZZ = tuple(f"fuzz-{s}-{n}" for s in fuzzplayer.STYLES for n in SEEDS)
DRIVER = ROOT / "c64"
OUT = ROOT / "out" / "residue"
MANIFEST = ROOT / "tests" / "residue_manifest.json"
PINS = (
    "deity-informant",
    "deity-informant-emitc",
    "jennings-handler",
    "vagrant-moses",
    "jennings",
    "deity-informant-6502",
    "deity-informant-analysis",
    "deity-informant-memory",
    "deity-informant-ir",
    "deity-informant-evidence",
    "pysidtracker",
)
DISPATCH = frozenset(("rd", "wr", "oob_rd", "oob_wr", "codechk", "cgen_rd"))
MACHINE_ORGS = ("CODE_ORG", "IMG_ORG")
IO = (memmap.IO_BASE, memmap.IO_LAST + 1)
BRANCHES = frozenset(op for op, (_, mode) in OPCODES.items() if mode == "rel")
RTS = OPCODE["RTS", "impl"]
ADDRESS_OPS = frozenset(("+", "-", "|", "&", ">>", "<<"))
WRAPS = cflow.WRAPS
OBJECT_CHECK = "cgen_out"


def _unlocal(detail):
    """A site's detail with the numbers of its locals `v<n>` dropped."""
    local = {n: "v" for n in csyntax.names(detail) if csyntax.numbered(n, "v")}
    return csyntax.rename(detail, local)


class Site(NamedTuple):
    """One residue: its kind, the original address that causes it and what it is."""

    kind: str
    pc: int
    detail: str

    def row(self):
        """[pc, detail] as the manifest stores it."""
        return [f"${self.pc:04X}", self.detail]


class Cell(NamedTuple):
    """A promoted variable on an instruction byte: its lvalue, address, instruction, role
    (`opcode`, `immediate`, `transfer` or `address`) and whether `cgen_var` reaches it.
    """

    lv: str
    at: int
    insn: int
    role: str
    reached: bool


def cell_role(a, s, mnemonic, mode):
    """The role of byte `a` of the instruction at `s`: its opcode, an immediate, the operand
    of a branch or JMP/JSR, or an address operand."""
    if a == s:
        return "opcode"
    if mode == "imm":
        return "immediate"
    if mode == "rel" or mnemonic in ("JMP", "JSR"):
        return "transfer"
    return "address"


class Lift(NamedTuple):
    """A generated translation with what the census reads of it."""

    psid: bytes
    text: str
    header: str
    info: dict
    tree: dict
    unit: cflow.Unit
    defs: dict
    voice_stores: frozenset = frozenset()
    held_sites: tuple = ()
    init_writes: int = 0


def generate(psid, out):
    """Lift of `psid`: its C and header written to out/gen.c and .h and parsed by clang."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    keep = {}
    c, h, info = transliterate(psid, "gen.h", keep=keep)
    c = accessors.bytewise(c, info)
    (out / "gen.c").write_text(c, encoding="utf-8")
    (out / "gen.h").write_text(h, encoding="utf-8")
    defs, _ = cflow.parse_header(h)
    defs.update(emission.bounds(info))
    tree = costs.ast(out / "gen.c", [out, DRIVER])
    return Lift(
        psid,
        c,
        h,
        info,
        tree,
        cflow.Unit(c, tree, cflow.regions(defs)),
        defs,
        emission.voice_stores(keep),
        tuple(emission.held_sites(keep["facts"], info)),
        emission.io_writes(keep, info),
    )


class Access(NamedTuple):
    """A memory access of a tune function: who, what, the address interval, its direction."""

    fn: str
    what: str
    lo: int
    hi: int
    store: bool


class Census:  # pylint: disable=too-many-instance-attributes
    """Residue sites of one lift (`tune` names its construct map and hand translation)."""

    def __init__(self, lf, tune=None):
        self.lf, self.tune, self.info = lf, tune, lf.info
        self.unit, self.defs = lf.unit, lf.defs
        self.constructs = (
            tuple(lf.info["provenance"].get("constructs", ())) + lf.held_sites
        )
        self.load, self.init, self.play, image = psid_parts(lf.psid)
        self.image = memory(lf.psid)
        self.inside = np.zeros(0x10000, bool)
        self.inside[self.load : self.load + len(image)] = True
        prov = self.info["provenance"]["functions"]
        self.entry = {
            **{p: f["entry"] for f in prov.values() for p in f.get("pieces", ())},
            **{n: f["entry"] for n, f in prov.items()},
        }
        self.entry.setdefault("cgen_init", self.init)
        self.nodes = {
            n: list(costs.walk(d))
            for n, d in costs.functions(lf.tree)
            if n in self.entry
        }
        self.held = emission.held_arrays(self.info, lf.header, self.defs)
        self.blocks = {
            f"B{b}": (k["org"], k["len"], k["padding"])
            for b, k in self.info.get("blocks", {}).items()
        }
        self.objects = cflow.objects(lf.header, self.defs)
        self._accesses = self._cells = None
        self._via = set()

    def _at(self, fn):
        """Original entry of a C function."""
        return self.entry[fn]

    # Memory.

    def _base(self, node):
        """Address interval of a pointer expression into a header array, or None."""
        node = cflow.strip(node, WRAPS)
        kind = node.get("kind")
        if kind == "DeclRefExpr":
            name = node["referencedDecl"]["name"]
            if name in self.info.get("memory", {}):
                org = self.info["memory"][name][0]
            else:
                org = self.defs.get(f"{name}_ORG")
            return None if org is None else (org, org)
        if kind == "BinaryOperator" and node["opcode"] in ("+", "-"):
            a, b = node["inner"]
            if "*" not in a["type"]["qualType"]:
                a, b = b, a
            p = self._base(a)
            if p is None or "*" in b["type"]["qualType"]:
                return None
            i = cflow.interval(b)
            if node["opcode"] == "-":
                i = (-i[1], -i[0])
            return p[0] + i[0], p[1] + i[1]
        return None

    def _within(self, base, lo, hi):
        """[lo, hi] clipped to the held array (else the block) holding address `base` (16
        bits outside)."""
        for org, n in [h[1:] for h in self.held] + [
            b[:2] for b in self.blocks.values()
        ]:
            if org <= base < org + n:
                return max(lo, org), min(hi, org + n - 1)
        return cflow.clip(lo, hi)

    def _object_runs(self, j, fn, what, lo, hi):
        """Reads of [lo, hi] confined to object `j`'s runs (all of it for no `j`)."""
        return [
            Access(fn, what, max(a, lo), min(b, hi), False)
            for a, b in self.objects.get(j, [(lo, hi)])
            if max(a, lo) <= min(b, hi)
        ]

    def _subscript(self, fn, node):
        p = self._base(node["inner"][0])
        if p is None:
            return []
        i = cflow.interval(node["inner"][1])
        what = cflow.norm(self.unit.src(node["inner"][0])).strip("()")
        if what in self.info.get("memory", {}):
            org, end = self.info["memory"][what]
            step = self.info.get("strides", {}).get(what, 1)
            lo, hi = max(org, p[0] + i[0] * step), min(end, p[1] + i[1] * step)
            if points := self.info.get("indices", {}).get(what):
                start, stop = max(0, i[0]), min(len(points) - 1, i[1])
                if start > stop:
                    return []
                lo, hi = points[start], points[stop]
        else:
            lo, hi = self._within(p[0], p[0] + i[0], p[1] + i[1])
        par = self.unit.parent.get(node["id"], {})
        lhs = par.get("inner", [{}])[0].get("id") == node["id"]
        store = lhs and (
            par.get("kind") == "CompoundAssignOperator"
            or par.get("opcode") in cflow.ASSIGNS
        )
        reads = not (store and par.get("opcode") == "=")
        if (
            cflow.array_name(self.unit, node["inner"][0], self.defs) in self.blocks
            and not store
        ):
            return self._object_runs(
                cflow.guard(self.unit.parent, node, OBJECT_CHECK), fn, what, lo, hi
            )
        out = [Access(fn, what, lo, hi, True)] if store else []
        return out + ([Access(fn, what, lo, hi, False)] if reads else [])

    def _call(self, fn, node):
        name = costs.callee(node)
        args = node["inner"][1:]
        if helper := emission.indexed(name, args, self.info):
            return [Access(fn, name, *helper)]
        if csyntax.numbered(name or "", costs.CHECKED) and len(args) == 2:
            p, y = cflow.interval(args[0]), cflow.interval(args[1])
            span = self.defs[f"{name[2:]}_ORG"], self.defs[f"{name[2:]}_LEN"]
            lo, hi = cflow.clip(p[0] + y[0], p[1] + y[1])
            lo, hi = max(lo, span[0]), min(hi, sum(span) - 1)
            return [Access(fn, name, lo, hi, False)] if lo <= hi else []
        block, _, check = (name or "").partition("c")
        if csyntax.numbered(block, "B") and check.isdecimal() and len(args) == 3:
            iv = np.add(cflow.interval(args[0]), cflow.interval(args[1]))
            return self._object_runs(int(check), fn, name, *cflow.clip(*iv))
        if name in DISPATCH - {"codechk"} and args:
            lo, hi = cflow.clip(*cflow.interval(args[0]))
            return [Access(fn, name, lo, hi, name in ("wr", "oob_wr"))]
        return []

    def accesses(self):
        """Every array access and dispatch call of the tune functions."""
        if self._accesses is None:
            out = []
            for fn, nodes in self.nodes.items():
                for n, _ in nodes:
                    if n.get("kind") == "ArraySubscriptExpr":
                        out += self._subscript(fn, n)
                    elif n.get("kind") == "CallExpr":
                        out += self._call(fn, n)
            self._accesses = out
        return self._accesses

    def _readers(self, lo, hi):
        """Who accesses any byte of [lo, hi], as `what@entry`."""
        who = sorted(
            {
                f"{a.what}@${self._at(a.fn):04X}"
                for a in self.accesses()
                if a.lo <= hi and lo <= a.hi
            }
        )
        return ", ".join(who) or "no access"

    def _held_mask(self, include_objects=False):
        """{array: bool mask of its bytes}."""
        return emission.held_masks(self.info, self.held, self.blocks, include_objects)

    def _table_regions(self):
        """Physical bounds for arrays and aliases, and row spans from their first row."""
        return emission.table_regions(self.info, self.held, self.unit.regs)

    @functools.cached_property
    def post_init(self):
        """Memory after init of the first song on sidtrace's PSID machine."""
        return np.frombuffer(bytes(boot(self.lf.psid, 0)[1].ram), np.uint8)

    def _init_cov(self):
        """jennings coverage of init over every song."""
        n = parse_sid_header(self.lf.psid).songs
        return coverage(self.lf.psid, [0] * n, list(range(n)), init=True)

    def _instruction_mask(self, cov):
        """Bytes of the lift's instructions and of those init executes."""
        lifted = np.zeros(0x10000, bool)
        lifted[list(self.info["starts"])] = True
        return instruction_bytes(self.post_init, lifted) | instruction_bytes(
            self.image, (cov.flags & EXEC) != 0
        )

    def logical_gaps(self):
        """Original address skips including fields packed without physical gaps."""
        return emission.hull_gaps(
            self.constructs,
            self._table_regions(),
            self._held_mask(),
            Site,
            logical=True,
        )

    def held_bytes(self, include_objects=False):
        """code-as-data: instruction bytes held in a data array; unwritten-held: bytes held
        outside the image that init does not write and no store of the C may reach."""
        cov = self._init_cov()
        code = self._instruction_mask(cov)
        stored = np.zeros(0x10000, bool)
        for a in self.accesses():
            if a.store:
                stored[a.lo : a.hi + 1] = True
        unwritten = ~self.inside & ~((cov.flags & WRITE) != 0) & ~stored
        unwritten[IO[0] : IO[1]] = False
        masks = self._held_mask(include_objects)
        out = emission.overlaps(masks, code, unwritten, self._readers, Site)
        projected = set(self.info.get("windows", {})) | set(
            self.info.get("state", {}).get("fields", {})
        )
        records = (
            r for r in self.constructs if include_objects or r.get("c") not in projected
        )
        return out + emission.hull_gaps(records, self._table_regions(), masks, Site)

    def replayed_init(self):
        """Init's effect replayed from tables instead of translated."""
        return emission.replayed_init(self.lf, self.init, Site)

    def cells(self):
        """[Cell] of each promoted variable on a byte of one of the lift's instructions."""
        if self._cells is None:
            mem = self.post_init
            owner = {}
            for s in self.info["starts"]:
                for a in range(s, s + int(LEN[mem[s]])):
                    owner[a] = s
            reached = self._var_cases()
            out = []
            state = self.info.get("state", {})
            addresses = dict(state.get("vars", {}))
            for name, points in state.get("fields", {}).items():
                addresses.update((f"{name}[{i}]", a) for i, a in enumerate(points))
            for lv, a in sorted(addresses.items(), key=lambda x: x[1]):
                if a in owner:
                    s = owner[a]
                    role = cell_role(a, s, *OPCODES[int(mem[s])])
                    out.append(Cell(lv, a, s, role, a in reached))
            self._cells = out
        return self._cells

    def counted(self):
        """[(Cell, where its role is counted)]: address-dispatch, address-value,
        extra-decisions or plain state."""
        sites = self.sites()
        valued = {s.pc for s in sites if s.kind == "address-value"}
        tested = {
            s.detail.split()[2] for s in sites if s.detail.startswith("opcode cell")
        }
        out = []
        for c in self.cells():
            if (
                c.role != "transfer"
                and c.reached
                or (c.role == "address" and c.insn in self._via)
            ):
                where = "address-dispatch"
            elif c.role == "transfer":
                where = "address-value" if c.insn in valued else "state"
            else:
                where = "extra-decisions" if c.lv in tested else "state"
            out.append((c, where))
        return out

    def _var_cases(self):
        """Addresses `cgen_var` finds a variable at: the cells reached by address."""
        org = self.defs.get("CODE_ORG", 0)
        return {
            org + cflow.constant(c["inner"][0])
            for n, d in costs.functions(self.lf.tree)
            if n == "cgen_var"
            for c, _ in costs.walk(d)
            if c.get("kind") == "CaseStmt"
        }

    def _cell_sites(self, kind, role, what):
        """One site per instruction whose operand cells have `role`."""
        per = {}
        for c in self.cells():
            if c.role == role:
                per.setdefault(c.insn, []).append(c.lv)
        return [
            Site(kind, s, f"{what} of ${s:04X}: {', '.join(lvs)}")
            for s, lvs in per.items()
        ]

    # Control and addressing.

    def _inlined(self):
        """{function: [functions all of whose instructions it also holds]}: the copies the
        printer inlined into it."""
        prov = self.info["provenance"]["functions"]
        pcs = {n: set(f["pcs"]) for n, f in prov.items() if n in self.nodes}
        return {
            f: [g for g, q in pcs.items() if g != f and q and q <= p]
            for f, p in pcs.items()
        }

    def _once(self, per_fn):
        """Sites of `{function: [Site]}`, a function's site dropped where it repeats one of a
        function inlined into it (equal up to the names of locals `v<n>`)."""
        inlined = self._inlined()
        out = []
        for fn, sites in per_fn.items():
            copies = Counter(
                _unlocal(s.detail)
                for g in inlined.get(fn, ())
                for s in per_fn.get(g, ())
            )
            for s in sites:
                key = _unlocal(s.detail)
                if copies[key]:
                    copies[key] -= 1
                else:
                    out.append(s)
        return out

    def address_dispatch(self):
        """Address dispatch: calls of cgen's dispatchers (one through address operand cells
        at each of their instructions), subscripts by a 16-bit machine address and cells
        reached by address."""
        pointers = {}
        for c in self.cells():
            if c.role == "address":
                pointers.setdefault(c.lv.split("[")[0], set()).add(c.insn)
        per_fn = {}
        for fn, nodes in self.nodes.items():
            for n, _ in nodes:
                kind = n.get("kind")
                if kind == "CallExpr" and (
                    costs.callee(n) in DISPATCH
                    or csyntax.numbered(costs.callee(n) or "", costs.CHECKED)
                ):
                    what = cflow.norm(self.unit.src(n))
                    names = (
                        costs.refs(n["inner"][1], "name")
                        if len(n["inner"]) > 1
                        else set()
                    )
                    pcs = set().union(*(pointers.get(v, ()) for v in names))
                    self._via |= pcs
                    per_fn.setdefault(fn, []).extend(
                        Site("address-dispatch", pc, what)
                        for pc in sorted(pcs or {self._at(fn)})
                    )
                elif kind == "ArraySubscriptExpr" and self._machine_index(n):
                    what = "subscript by address " + cflow.norm(self.unit.src(n))
                    per_fn.setdefault(fn, []).append(
                        Site("address-dispatch", self._at(fn), what)
                    )
        transfers = {c.insn for c in self.cells() if c.role == "transfer"}
        return self._once(per_fn) + [
            Site("address-dispatch", c.at, f"{c.lv} reached by address")
            for c in self.cells()
            if c.reached and c.insn not in transfers
        ]

    def _machine_index(self, node):
        """Whether a subscript of a held array `X` (a slice's macro resolved) adds a
        non-constant 16-bit machine address less `X_ORG`, not an offset into `X`."""
        name = cflow.array_name(self.unit, node["inner"][0], self.defs)
        terms = cflow.terms(node["inner"][1])
        base = cflow.strip(node["inner"][0], WRAPS)
        if name is None and base.get("opcode") in ("+", "-"):
            terms += cflow.terms(base)
            name = next(
                (
                    t["referencedDecl"]["name"]
                    for _, t in terms
                    if "*" in t["type"]["qualType"]
                    and f"{t.get('referencedDecl', {}).get('name')}_ORG" in self.defs
                ),
                None,
            )
        terms = [(s, t) for s, t in terms if "*" not in t["type"]["qualType"]]
        if name not in {a for a, _, _ in self.held}:
            return False
        org = self.defs[f"{name}_ORG"]
        if all(cflow.constant(t) is not None for _, t in terms):
            return False
        return any(s < 0 and cflow.constant(t) == org for s, t in terms)

    def _machine_literal(self, node):
        """Which machine origin an integer literal spells (CODE_ORG, IMG_ORG), or None."""
        at = costs.offset(node)
        if node.get("kind") != "IntegerLiteral" or at is None:
            return None
        return next((o for o in MACHINE_ORGS if self.lf.text.startswith(o, at)), None)

    def _address_expr(self, node):
        """The largest address expression around a machine literal, and its use."""
        par = self.unit.parent
        top = node
        while par.get(top["id"], {}).get("kind") in WRAPS or (
            par.get(top["id"], {}).get("opcode") in ADDRESS_OPS
        ):
            top = par[top["id"]]
        use = par.get(top["id"], {})
        if use.get("opcode") in COMPARE:
            return top, "compared"
        if use.get("kind") == "CallExpr":
            return top, "argument"
        if use.get("opcode") in ("=",) or use.get("kind") == "VarDecl":
            return top, "stored"
        return top, "value"

    def _switch_pc(self, cases):
        """The printed switch's computed jump whose targets best hold `cases`, or None."""
        jumps = {int(k): set(v) for k, v in self.info["jumps"].items()}
        cand = [
            p
            for p in self.info["provenance"].get("switches", jumps)
            if p in jumps and cases <= jumps[p]
        ]
        if not cand:
            return None
        best = min(len(jumps[p] - cases) for p in cand)
        cand = [p for p in cand if len(jumps[p] - cases) == best]
        return cand[0] if len(cand) == 1 else None

    def address_value(self):
        """Machine addresses as values: CODE_ORG/IMG_ORG in tune code (a switch over code
        addresses one site) and the operand cells of transfers without such a switch."""
        out = set()
        for fn, nodes in self.nodes.items():
            switches = {}
            for n, _ in nodes:
                if self._machine_literal(n) is None:
                    continue
                sw = cflow.switch_of(self.unit.parent, n)
                if sw is not None:
                    switches[sw["id"]] = sw
                    continue
                top, use = self._address_expr(n)
                inner = top
                while inner.get("opcode") not in ("+", "-") and inner.get("inner"):
                    if inner.get("kind") in WRAPS or inner.get("opcode") in ADDRESS_OPS:
                        inner = inner["inner"][0]
                    else:
                        break
                v = cflow.constant(inner)
                addr = (
                    f"${v:04X}" if v is not None else cflow.norm(self.unit.src(inner))
                )
                out.add(Site("address-value", self._at(fn), f"{use} {addr}"))
            for sw in switches.values():
                cases = {
                    cflow.constant(c["inner"][0])
                    for c, _ in costs.walk(sw)
                    if c.get("kind") == "CaseStmt"
                }
                pc = self._switch_pc(cases)
                out.add(
                    Site(
                        "address-value",
                        self._at(fn) if pc is None else pc,
                        f"switch over {len(cases)} code addresses",
                    )
                )
        switched = {s.pc for s in out if s.detail.startswith("switch over")}
        cells = self._cell_sites("address-value", "transfer", "transfer operand")
        return sorted(out | {s for s in cells if s.pc not in switched})

    def flags_value(self):
        """The status register packed as a byte: an `|` of the constant bits $30 with
        shifted flags."""
        per_fn = {}
        for fn, nodes in self.nodes.items():
            for n, _ in nodes:
                if (
                    n.get("opcode") != "|"
                    or cflow.outer(self.unit.parent, n).get("opcode") == "|"
                ):
                    continue
                leaves = list(cflow.or_leaves(n))
                if any(cflow.constant(x) == 0x30 for x in leaves) and any(
                    cflow.strip(x, WRAPS).get("opcode") == "<<" for x in leaves
                ):
                    site = Site(
                        "flags-value", self._at(fn), cflow.norm(self.unit.src(n))
                    )
                    per_fn.setdefault(fn, []).append(site)
        return self._once(per_fn)

    def traps(self):
        """Each trap of the C once, by what it stands for (`trap_info`): a translatable
        deopt, a redundant guard (implied-guard) or a guard on invalid input
        (invalid-input-guard)."""
        traps = {int(k): v for k, v in self.info["traps"].items()}
        meta = {int(k): v for k, v in self.info.get("trap_info", {}).items()}
        out = {}
        for fn, nodes in self.nodes.items():
            for n, _ in nodes:
                if n.get("kind") == "CallExpr" and costs.callee(n) == "trap":
                    k = cflow.constant(n["inner"][1])
                    if k not in out and k not in traps:
                        out[k] = Site("deopt", self._at(fn), f"trap({k}) untabled")
                    elif k not in out:
                        kind, why = trap_class(meta.get(k))
                        out[k] = Site(kind, traps[k][1], f"trap({k}) {why}")
        return list(out.values())

    def gotos(self):
        """Machine edges and source-labelled transfers beyond the construct map."""
        return emission.gotos(self.info["provenance"], self._mapped_gotos(), Site)

    def stray_functions(self):
        """Functions for no procedure nor shared tail of the original."""
        fns = self.info["provenance"]["functions"]
        bounded = shared_tails(self.post_init, self.info, self._procedures())
        return [
            Site("stray-function", f["entry"], f"function {n} at no procedure entry")
            for n, f in sorted(fns.items(), key=lambda x: x[1]["entry"])
            if n in self.nodes
            and not f["index"]
            and f["entry"] not in bounded
            and not self._jsr_dispatch(f)
        ]

    def constant_voices(self):
        """Constant addresses for the original's voice families."""
        return emission.constant_voices(
            self.lf, self.constructs, self.nodes.values(), Site
        )

    def _procedures(self):
        """The original's procedure entries: init, play, the stub that enters play as the
        driver does (`info["entry"]`) and every target of a JSR of the lift's instructions,
        its operand in the loaded image or as init leaves it, or each target `info["jumps"]`
        gives a JSR whose operand the program writes."""
        out = {self.init, self.play, self.info.get("entry", self.play)}
        jumps = {int(k): v for k, v in self.info["jumps"].items()}
        for mem in (self.image, self.post_init):
            for s in self.info["starts"]:
                if int(mem[s]) == JSR:
                    out.add(int(mem[s + 1]) | int(mem[s + 2]) << 8)
                    out.update(jumps.get(s, ()))
        return out

    def _jsr_dispatch(self, f):
        """Whether a function is the dispatch of a computed JSR over its targets: entered at
        that JSR, every JSR reaching it with the same target set (`info["jumps"]`)."""
        mem, e = self.post_init, f["entry"]
        targets = {int(k): set(v) for k, v in self.info["jumps"].items()}
        edges = [s for s, t in f["calls"] if t == e] or [None]
        return int(mem[e]) == JSR and all(
            s is not None
            and int(mem[s]) == JSR
            and targets.get(s) == targets.get(e, ())
            for s in edges
        )

    def _mapped_gotos(self):
        """The construct map's goto edges from the lifted code (none without a map)."""
        if self.tune is None:
            return set()
        starts = set(self.info["starts"])
        return {
            tuple(e)
            for c in load(self.tune)["constructs"]
            if c["kind"] == "goto"
            for e in c["edges"]
            if e[0] in starts
        }

    def extra_decisions(self):
        """Decision points that are no original branch: tests of an opcode cell, and per
        function those beyond the original's branches (a trap test counts as its trap, a
        bounds test before a dispatcher as address-dispatch)."""
        starts = set(self.info["starts"])
        opcode_cells = {
            lv
            for lv, a in self.info.get("state", {}).get("vars", {}).items()
            if a in starts
        }
        flags = self._flag_cells()
        prov = self.info["provenance"]["functions"]
        jumps = {int(k) for k in self.info["jumps"]}
        out = []
        for fn, nodes in self.nodes.items():
            atoms = tested = 0
            for n, up in nodes:
                for atom in self._decisions(n, up):
                    names = costs.refs(atom, "name")
                    cells = sorted(names & opcode_cells)
                    if cells and not set(cells) <= flags:
                        cell = next(c for c in cells if c not in flags)
                        a = self.info.get("state", {}).get("vars", {})[cell]
                        out.append(
                            Site("extra-decisions", a, f"opcode cell {cell} tested")
                        )
                    elif cells:
                        atoms, tested = atoms + 1, tested + 1
                    elif not cflow.arm_calls(n, DISPATCH):
                        atoms += 1
            if fn not in prov:
                continue
            pcs = prov[fn]["pcs"]
            branches = tested + sum(
                int(self.image[p]) in BRANCHES or p in jumps for p in pcs
            )
            if atoms > branches:
                out.append(
                    Site(
                        "extra-decisions",
                        self._at(fn),
                        f"{atoms} decision points, {branches} original branches",
                    )
                )
        return out

    def _flag_cells(self):
        """The opcode cells whose value set `info` bounds: each with a finite value set in
        `state.opcodes`, else one an `opcode` guard checks (trap_info), its `ok` the values
        the C takes as the program's, a trap the rest."""
        valued = {
            int(a)
            for a, o in self.info.get("state", {}).get("opcodes", {}).items()
            if o.get("values")
        }
        guarded = [
            g["addr"]
            for t in self.info.get("trap_info", {}).values()
            for g in t["guards"]
            if g["kind"] == "opcode" and g.get("addr") and g.get("ok")
        ]
        return {
            lv
            for lv, a in self.info.get("state", {}).get("vars", {}).items()
            if a in valued or any(lo <= a <= hi for lo, hi in guarded)
        }

    def _decisions(self, n, up=None):
        """The atoms of the condition a statement or expression decides; none for a test
        with an arm that traps, the statement after an `if` whose arm leaves its arm too.
        """
        kind, inner = n.get("kind"), n.get("inner", ())
        if kind == "SwitchStmt":
            return [inner[0]]
        if kind == "IfStmt" and any(
            cflow.calls(s, ("trap",)) for s in inner[1:] + cflow.after_if(n, up)
        ):
            return []
        at = CONDITION.get(kind)
        if at is None or at >= len(inner) or not inner[at]:
            return []
        return [a for a in cflow.atoms(inner[at]) if cflow.constant(a) is None]

    def sites(self):
        """Every residue site of the lift, sorted."""
        found = self.held_bytes() + self.replayed_init() + self.address_dispatch()
        found += self.address_value() + self.flags_value() + self.traps()
        found += self.gotos() + self.stray_functions() + self.constant_voices()
        found += self.extra_decisions() + emission.sites(self.info, Site)
        order = KINDS + (GUARD,)
        return sorted(found, key=lambda s: (order.index(s.kind), s.pc, s.detail))


def fuzz_psid(name):
    """The PSID of fuzz target `fuzz-<style>-<seed>`."""
    _, style, seed = name.split("-")
    return assemble(fuzzplayer.player(style, int(seed)))[0]


def target(name, out=OUT):
    """(psid, tune or None) of a target: a tune name, `fuzz-<style>-<seed>`, or a PSID path."""
    out = pathlib.Path(out) / pathlib.Path(name).stem
    if name in TUNES:
        return (ROOT / load(name)["psid"]).read_bytes(), name, out
    if name.startswith("fuzz-"):
        return fuzz_psid(name), None, out
    return pathlib.Path(name).read_bytes(), None, out


def census(name, out=OUT, cells=False, storage=False):
    """Sorted residue sites of a target (`cells`: its instruction-byte cells, counted)."""
    psid, tune, where = target(name, out)
    c = Census(generate(psid, where), tune)
    if storage:
        return c.held_bytes(include_objects=True)
    return c.counted() if cells else c.sites()


def group(name):
    """The manifest's cause group of a target: the tune, or the fuzz style."""
    if name.startswith("fuzz-"):
        return name.rsplit("-", 1)[0]
    return pathlib.Path(name).stem


def by_kind(sites):
    """{kind: [[pc, detail], ...]} of sites, in order."""
    out = {}
    for s in sites:
        out.setdefault(s.kind, []).append(s.row())
    return out


def run_all(names, jobs, out=OUT, cells=False, storage=False):
    """{name: census(name, out, cells)} of targets, `jobs` at a time."""
    if jobs <= 1 or len(names) == 1:
        return {
            n: census(n, out, cells, storage)
            for n in tqdm(names, desc="residue", unit="lift")
        }
    found = {}
    with concurrent.futures.ProcessPoolExecutor(
        jobs, multiprocessing.get_context("forkserver")
    ) as ex, tqdm(total=len(names), desc="residue", unit="lift") as progress:
        futs = {ex.submit(census, n, out, cells, storage): n for n in names}
        for f in concurrent.futures.as_completed(futs):
            found[futs[f]] = f.result()
            progress.update()
    return {n: found[n] for n in names}


def read_manifest(path=MANIFEST):
    """The committed manifest, or an empty one."""
    if not path.exists():
        return {"pins": {}, "causes": {}, "sites": {}, "informational": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def recorded(m, name):
    """{kind: rows} a manifest records for a target: its residue and informational sites."""
    return {**m["sites"].get(name, {}), **m.get("informational", {}).get(name, {})}


def manifest(found, old):
    """A manifest of `found` sites, residue (`sites`) apart from the informational guards,
    keeping `old` causes of each (group, kind) still present; a new one's cause is empty
    until written."""
    sites = {n: by_kind(x for x in s if x.kind != GUARD) for n, s in found.items()}
    info = {n: by_kind(x for x in s if x.kind == GUARD) for n, s in found.items()}
    causes = {}
    for n in found:
        g = group(n)
        causes.setdefault(g, {})
        for k in {**sites[n], **info[n]}:
            causes.setdefault(g, {})[k] = old.get("causes", {}).get(g, {}).get(k, "")
    return {
        "pins": {p: importlib.metadata.version(p) for p in PINS},
        "causes": {g: dict(sorted(c.items())) for g, c in sorted(causes.items())},
        "sites": sites,
        "informational": {n: rows for n, rows in info.items() if rows},
    }


def diff(expected, got):
    """(missing, new) site rows of one target's {kind: rows} against the manifest's."""
    e = Counter((k, *r) for k, rows in expected.items() for r in rows)
    g = Counter((k, *r) for k, rows in got.items() for r in rows)
    return sorted((e - g).elements()), sorted((g - e).elements())


def report(name, sites, kinds):
    """Text lines of a target's sites grouped by kind."""
    lines = [f"{name}:"]
    per = by_kind(s for s in sites if not kinds or s.kind in kinds)
    for k in KINDS + (GUARD,):
        if kinds and k not in kinds:
            continue
        rows = per.get(k, [])
        note = " (informational, not residue)" if k == GUARD else ""
        lines.append(f"  {k}: {len(rows)}{note}")
        lines += [f"    {pc} {d}" for pc, d in rows]
    return lines


def main(argv=None):
    """CLI entry point: print each target's sites, or write the manifest."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("targets", nargs="*", help="tune, fuzz-<style>-<seed> or PSID")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--kind", action="append", choices=KINDS + (GUARD,), default=[])
    ap.add_argument(
        "--storage",
        action="store_true",
        help="include instance fields and per-state objects in storage checks",
    )
    ap.add_argument("--write-manifest", action="store_true", help="every tune and fuzz")
    ap.add_argument(
        "--cells", action="store_true", help="instruction-byte cells and their kind"
    )
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    ap.add_argument("-j", "--jobs", type=int, default=8)
    args = ap.parse_args(argv)
    names = args.targets or (list(TUNES + FUZZ) if args.write_manifest else [])
    if not names:
        ap.error("no targets")
    if args.storage and (args.write_manifest or args.cells):
        ap.error("--storage needs a standalone report")
    found = run_all(
        names, args.jobs, args.out, args.cells and not args.write_manifest, args.storage
    )
    if args.cells and not args.write_manifest:
        for n, rows in found.items():
            print(f"{n}:", Counter(w for _, w in rows))
            for c, w in rows:
                print(f"  ${c.at:04X} {c.lv}: {c.role} of ${c.insn:04X} -> {w}")
        return 0
    if args.write_manifest:
        new = manifest(found, read_manifest())
        MANIFEST.write_text(json.dumps(new, indent=1) + "\n", encoding="utf-8")
        todo = [
            f"{g} {k}" for g, c in new["causes"].items() for k, v in c.items() if not v
        ]
        print(
            f"{MANIFEST}: {len(found)} targets; causes to write: {', '.join(todo) or 'none'}"
        )
        return 0
    if args.json:
        out = {
            n: by_kind(s for s in sites if not args.kind or s.kind in args.kind)
            for n, sites in found.items()
        }
        print(json.dumps(out, indent=1))
        return 0
    for n, sites in found.items():
        print("\n".join(report(n, sites, args.kind)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
