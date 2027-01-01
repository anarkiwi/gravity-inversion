"""Value flow of a generated C's LLVM IR: what each load, store and call derives from, and
the def-use webs of its cells (docs/flowgraph.md)."""

from collections import defaultdict

import llvmlite.binding as llvm
import networkx as nx
from llvm_irbridge.llvm import operands, split_type

from sidlifter import irmodule


def sroa(text):
    """The module of ``text`` with its locals promoted to SSA values (SROA): each C array
    read stays one ``load`` with its source location."""
    mod = llvm.parse_assembly(text)
    pb = llvm.create_pass_builder(
        irmodule.target(), llvm.create_pipeline_tuning_options()
    )
    fpm = llvm.create_new_function_pass_manager()
    fpm.add_sroa_pass()
    for f in mod.functions:
        if not f.is_declaration:
            fpm.run(f, pb)
    return mod


def locations(printed):
    """``{function: [(line, column)]}`` of each instruction in the printed module's order."""
    locs, out, fn, cases = irmodule.positions(printed), {}, None, False
    for line in printed.split("\n"):
        d = irmodule.defined(line)
        if d:
            fn = d[0]
            out[fn] = []
        elif line.startswith("}"):
            fn = None
        elif cases and line.startswith("    "):
            continue
        elif line.startswith("  switch ") and line.endswith("["):
            # LLVM emits a switch's location on the closing bracket.
            cases = True
        elif fn and line.startswith("  ") and not line.lstrip().startswith(";"):
            cases = False
            out[fn].append(locs.get(irmodule.location(line), (0, 0)))
    return out


def bases(printed):
    """``{array: global}`` of the constant pointer arrays whose elements all point into one
    global (a per-voice pointer table)."""
    named, out = irmodule.types(printed), {}
    for line in printed.split("\n"):
        name = irmodule.symbol(line[1:])
        head, pointers, elems = line.partition(" x ptr] [")
        if line[:1] != "@" or not pointers or " constant [" not in head:
            continue
        elems = operands(elems.rpartition("]")[0])
        cells = (irmodule.pointer(split_type(e)[1], named) for e in elems)
        into = {cell[0] for cell in cells if cell}
        if len(into) == 1:
            out[name] = into.pop()
    return out


def _scope(fn):
    """``(defs, params)`` of function ``fn``: its instructions by text, its parameters'
    positions by text."""
    defs = {str(i).strip(): i for b in fn.blocks for i in b.instructions}
    return defs, {str(a).strip(): k for k, a in enumerate(fn.arguments)}


def _constant(defs, op):
    """The constant sum of an index operand's terms under ``defs``, 0 where none."""
    ins = defs.get(str(op).strip())
    if ins is None:
        if op.value_kind != llvm.ValueKind.constant_int:
            return 0
        half = 1 << op.type.type_width - 1
        return (op.get_constant_value() + half) % (2 * half) - half
    if ins.opcode in ("add", "zext", "sext", "trunc"):
        return sum(_constant(defs, o) for o in ins.operands)
    return 0


def merge_cells(cells):
    """The cell of a set of cells: their one cell, else the one global at offset 0, else
    none."""
    if len(cells) == 1:
        return next(iter(cells))
    gs = {g for g, _ in cells}
    return (gs.pop(), 0) if len(gs) == 1 and None not in gs else (None, 0)


#: The virtual exit every returning block joins, for post-dominators.
EXIT = ("exit",)


class Gates:
    """Control dependence (Ferrante, Ottenstein and Warren) of a graph ``{node: (acc,
    succ)}`` returning at ``exits``: ``under(b)`` the branches node ``b`` is transitively
    control dependent on (the iterated post-dominance frontier), :meth:`of` those of a set.
    """

    def __init__(self, blocks, exits):
        self.blocks, self.exits, self.pred, self.memo = blocks, list(exits), {}, {}
        for b, (_, succ) in blocks.items():
            for t in succ:
                self.pred.setdefault(t, []).append(b)
        rev = nx.DiGraph((s, b) for b, (_, succ) in blocks.items() for s in succ)
        rev.add_nodes_from(blocks)
        rev.add_edges_from((EXIT, b) for b in self.exits)
        self.cd = nx.DiGraph()
        if self.exits:
            self.cd.add_edges_from(
                (a, b)
                for b, fr in nx.dominance_frontiers(rev, EXIT).items()
                for a in fr
            )
        self.live = self._back(())

    def under(self, b):
        """The branches ``b`` is transitively control dependent on, itself when on a cycle."""
        if b not in self.memo:
            got = set()
            if b in self.cd:
                got = nx.ancestors(self.cd, b)
                if any(
                    p == b or p in got and b in nx.ancestors(self.cd, p)
                    for p in self.cd.predecessors(b)
                ):
                    got.add(b)
            self.memo[b] = got
        return self.memo[b]

    def reachable(self, entry):
        """Blocks reachable from the function entry."""
        seen, todo = set(), [entry]
        while todo:
            b = todo.pop()
            if b not in seen:
                seen.add(b)
                todo.extend(self.blocks[b][1])
        return seen

    def _back(self, stop):
        seen, todo = set(), list(self.exits)
        while todo:
            b = todo.pop()
            if b not in seen and b not in stop:
                seen.add(b)
                todo += self.pred.get(b, ())
        return seen

    def of(self, at):
        """The branches a statement run at every node of ``at`` is transitively control
        dependent on: those with a successor every path to exit from which passes ``at`` and
        one some path from which avoids it (successors reaching no exit, a call that never
        returns, not counted), and those they are (:meth:`under`)."""
        avoid = self._back(at)
        direct = {
            b
            for b, (_, succ) in self.blocks.items()
            if len(succ) > 1
            and {t in avoid for t in succ if t in self.live} == {True, False}
        }
        return direct.union(*(self.under(b) for b in direct))


def _mandatory(gates, effects):
    """Effects common to every finite path from each live block to a return."""
    local = {b: set().union(*(e for e, _ in seq)) for b, seq in effects.items()}
    must = {b: local.get(b, set()) for b in gates.exits}
    todo = list(must)
    while todo:
        b = todo.pop()
        for p in gates.pred.get(b, ()):
            required = must[b] | local.get(p, set())
            if p in must:
                if must[p] <= required:
                    continue
                required &= must[p]
            must[p] = required
            todo.append(p)
    return must


def _decisions(fn, entry, gates, effects):
    """A branch decides a target if some live successors require it and others
    can avoid it. Import nested decisions only where the rest of the caller can
    avoid the same target. Include the caller's enclosing branches in both cases.
    """
    must = _mandatory(gates, effects)
    decisions = defaultdict(set)
    for b in gates.live:
        paths = [must[t] for t in gates.blocks[b][1] if t in must]
        suffix = set.intersection(*paths) if paths else set()
        for target in set().union(*paths) - suffix:
            decisions[target].add((fn, b))
            decisions[target].update((fn, a) for a in gates.under(b))
        for required, child in reversed(effects[b]):
            for target, branches in child.items():
                if target not in suffix:
                    decisions[target].update(branches)
                    decisions[target].update((fn, a) for a in gates.under(b))
            suffix.update(required)
    return must[entry], decisions


NEVER = ("never",)


def successors(end):
    """The names of the blocks a terminator leads to, a branch's taken one first."""
    block = llvm.ValueKind.basic_block
    found = [o.name for o in end.operands if o.value_kind == block]
    return found[::-1] if end.opcode == "br" else found


def control_graph(fn, *, exits=("ret",)):
    """Terminators, successors and control dependence of an LLVM function."""
    ends = {b.name: list(b.instructions)[-1] for b in fn.blocks}
    succ = {b: successors(t) for b, t in ends.items()}
    gates = Gates(
        {b: ((), s) for b, s in succ.items()},
        [b for b, t in ends.items() if t.opcode in exits],
    )
    return ends, succ, gates


def deciders(succ, cands, leaf):
    """The blocks of ``cands`` that decide which value a merge takes (gated SSA): those whose
    successors' gating expressions differ. A successor's expression is the value ``leaf(t,
    s)`` gives for stepping from ``t`` to ``s`` when it ends there, else ``(block, its
    successors' expressions)`` or their one common expression; one reaching no leaf is
    not counted, one on a cycle differs from every other."""
    memo, active = {}, set()

    def kids(t):
        got = []
        for s in succ[t]:
            v = leaf(t, s)
            got.append(expr(s) if v is None else ("v", v))
        return [k for k in got if k != NEVER]

    def expr(t):
        if t in memo:
            return memo[t]
        if t in active:
            return ("cycle", t, object())
        active.add(t)
        got = kids(t)
        if not got:
            r = NEVER
        elif all(k == got[0] for k in got):
            r = got[0]
        else:
            r = (t, tuple(got))
        active.discard(t)
        memo[t] = r
        return r

    return {a for a in cands if len(set(kids(a))) > 1}


class Flow:  # pylint: disable=too-many-instance-attributes
    """Value sources of one module: what each load's address, each stored value, each call
    argument, each return and each branch condition derives from, as loads, arguments and
    returns; ``control`` the branches each store and ``io_write`` runs under."""

    def __init__(self, mod):
        printed = str(mod)
        self.loc = locations(printed)
        self.bases, self.named = bases(printed), irmodule.types(printed)
        self.reads, self.stores, self.args, self.rets, self.cfg = {}, [], {}, {}, {}
        self.where, self.calls, self.conds, self.exits = {}, [], {}, {}
        self.gates, self.shape, self.actuals, self.arity = {}, {}, {}, {}
        self.argcells = self._argcells(mod)
        for fn in mod.functions:
            if not fn.is_declaration and not irmodule.helper(fn.name):
                self._function(fn)
        self._choices()
        self.control = self._control()
        for t, (fn, deps) in self.gates.items():
            if deps:
                f = self.control.setdefault(t, {})
                f[fn] = f.get(fn, frozenset()) | deps

    def _cell(self, fn, defs, params, op):
        """``(global, constant byte offset)`` of a pointer in function ``fn``, its index terms
        dropped; a parameter's from its actuals (:meth:`_argcells`)."""
        s = str(op).lstrip()
        if s.startswith("@"):
            return op.name, 0
        if s.strip() in params:
            return self.argcells.get((fn, params[s.strip()]), (None, 0))
        ins = defs.get(s.strip())
        if ins is None:
            p = irmodule.pointer(s[4:] if s.startswith("ptr ") else s, self.named)
            return (p[0], p[1] or 0) if p else (None, 0)
        ops = list(ins.operands)
        if ins.opcode == "load":
            g = self._cell(fn, defs, params, ops[0])[0]
            return (self.bases[g], 0) if g in self.bases else (None, 0)
        if ins.opcode != "getelementptr":
            return None, 0
        g, c = self._cell(fn, defs, params, ops[0])
        ty = irmodule.source_type(str(ins))
        return g, c + irmodule.offset(
            ty, [_constant(defs, o) for o in ops[1:]], self.named
        )

    def _argcells(self, mod):
        """``{(function, parameter): cell}`` of each pointer parameter (:meth:`_cell`): the one
        cell every call passes, else the global they all point into, else none; to a fixpoint
        over parameters passed on."""
        scopes = [
            (fn.name, *_scope(fn))
            for fn in mod.functions
            if not fn.is_declaration and not irmodule.helper(fn.name)
        ]
        self.argcells, got = {}, None
        for _ in range(len(scopes) + 1):
            passed = {}
            for name, defs, params in scopes:
                for ins in defs.values():
                    ops = list(ins.operands)
                    if ins.opcode != "call":
                        continue
                    for k, o in enumerate(ops[:-1]):
                        if str(o.type) == "ptr":
                            passed.setdefault((ops[-1].name, k), set()).add(
                                self._cell(name, defs, params, o)
                            )
            got = {a: merge_cells(cs) for a, cs in passed.items()}
            if got == self.argcells:
                break
            self.argcells = got
        return got

    def _function(self, fn):  # pylint: disable=too-many-locals,too-many-statements
        defs, params = _scope(fn)

        def cell(op):
            return self._cell(fn.name, defs, params, op)

        memo, gmemo, where, blocks = {}, {}, iter(self.loc[fn.name]), {}
        ends, succ, gates = control_graph(fn)
        branches = {b for b, t in ends.items() if len(succ[b]) > 1}

        def cond(a):
            return list(ends[a].operands)[0]

        home = {str(i).strip(): b.name for b in fn.blocks for i in b.instructions}

        def selectors(s):
            """The branch blocks deciding which incoming value phi ``s`` takes (gated SSA):
            those an incoming edge is control dependent on and its block is not
            (:func:`deciders`)."""
            values = [str(o).strip() for o in defs[s].operands]
            incoming = list(zip(values, (b.name for b in defs[s].incoming_blocks)))
            join = home[s]
            cands = set().union(
                *(gates.under(p) | ({p} & branches) for _, p in incoming)
            )
            cands -= gates.under(join)

            def leaf(t, x):
                return (
                    next((v for v, p in incoming if p == t), None)
                    if x == join
                    else None
                )

            return deciders(succ, cands, leaf)

        def node(op):
            s = str(op).strip()
            if s in params:
                return frozenset([("arg", fn.name, params[s])])
            ins = defs.get(s)
            if ins is None:
                return frozenset()
            if s not in memo:
                memo[s] = frozenset()
                memo[s] = sources(ins, s)
            return memo[s]

        def sources(ins, s):
            ops = list(ins.operands)
            if ins.opcode == "load" or self._helper(ins):
                return frozenset([("ld", fn.name, s)])
            if ins.opcode == "call":
                return frozenset([("ret", ops[-1].name)])
            ops = ops[1:] if ins.opcode == "select" else ops
            return frozenset().union(*(node(o) for o in ops))

        def gate(op):
            """What decides which value ``op`` takes (phi and ``select`` selectors): their
            conditions' sources and gates, as :meth:`loads` resolves them, the gates of
            arguments and returns as ``("garg", fn, k)`` and ``("gret", fn)``."""
            s = str(op).strip()
            if s in params:
                return frozenset([("garg", fn.name, params[s])])
            ins = defs.get(s)
            if ins is None or ins.opcode == "load" or self._helper(ins):
                return frozenset()
            if ins.opcode == "call":
                return frozenset([("gret", list(ins.operands)[-1].name)])
            if s not in gmemo:
                gmemo[s] = frozenset()
                ops = list(ins.operands)
                conds = ops[:1] if ins.opcode == "select" else []
                if ins.opcode == "phi":
                    conds = [cond(a) for a in selectors(s)]
                gmemo[s] = frozenset().union(
                    *(gate(o) for o in ops), *(node(c) | gate(c) for c in conds)
                )
            return gmemo[s]

        for b in fn.blocks:
            acc = []
            for i in b.instructions:
                loc, s, ops = next(where), str(i).strip(), list(i.operands)
                if i.opcode == "load":
                    key = cell(ops[0])
                    self.reads[("ld", fn.name, s)] = (fn.name, loc, key, node(ops[0]))
                    acc.append(("load", key, ("ld", fn.name, s)))
                elif self._helper(i):
                    deps = frozenset().union(*(node(o) for o in ops[:-1]))
                    span = ops[-1].name[2:] if ops[-1].name.startswith("rdC") else None
                    self.reads[("ld", fn.name, s)] = (fn.name, loc, (span, None), deps)
                elif i.opcode == "call":
                    deps = [node(o) for o in ops[:-1]]
                    for k, d in enumerate(deps):
                        self.args.setdefault((ops[-1].name, k), set()).update(d)
                        self.args.setdefault(("g", ops[-1].name, k), set()).update(
                            gate(ops[k])
                        )
                    self.actuals[len(self.calls)] = [str(o).strip() for o in ops[:-1]]
                    self.arity[ops[-1].name] = len(ops) - 1
                    if ops[-1].name == "io_write" and len(ops) > 2:
                        self.gates[("io", len(self.calls))] = (fn.name, gate(ops[1]))
                    base = _constant(defs, ops[0]) & 0xFFFF if len(ops) > 1 else 0
                    self.calls.append((fn.name, loc, ops[-1].name, deps, base))
                    acc.append(("call", ops[-1].name, len(self.calls) - 1))
                elif i.opcode == "store":
                    key = cell(ops[1])
                    self.stores.append((key, node(ops[0])))
                    self.where[len(self.stores) - 1] = (fn.name, loc, node(ops[1]))
                    self.gates[("st", len(self.stores) - 1)] = (fn.name, gate(ops[0]))
                    acc.append(("store", key, len(self.stores) - 1))
                elif i.opcode == "ret":
                    self.exits.setdefault(fn.name, set()).add(b.name)
                    self.rets.setdefault(fn.name, set()).update(
                        node(ops[0]) if ops else ()
                    )
                    self.rets.setdefault(("g", fn.name), set()).update(
                        gate(ops[0]) if ops else ()
                    )
                elif i.opcode == "switch" or i.opcode == "br" and len(ops) == 3:
                    self.conds[fn.name, b.name] = node(ops[0]) | gate(ops[0])
            blocks[b.name] = (
                acc,
                succ[b.name],
            )
        self.cfg[fn.name] = (next(iter(fn.blocks)).name, blocks)
        self.shape[fn.name] = (succ, gates, lambda a: node(cond(a)) | gate(cond(a)))

    def _choices(self):
        """Gate each parameter by the branches deciding which call site passes it: in each
        function, among the blocks ending in a tail call (:meth:`_tails`) reaching the
        callee (it or a function calling it, transitively), those whose actuals differ
        (:func:`deciders`), but not those deciding whether it is called at all."""
        callees = {}
        for fn, (_, bl) in self.cfg.items():
            callees[fn] = {
                k for acc, _ in bl.values() for kind, k, _ in acc if kind == "call"
            }
        reach = nx.transitive_closure(
            nx.DiGraph((f, g) for f, gs in callees.items() for g in gs)
        )
        for fn, (succ, gates, cond) in self.shape.items():
            blocks = self.cfg[fn][1]
            last = self._tails(blocks)
            for g in reach.successors(fn) if fn in reach else ():
                at = {}
                for b, (acc, _) in blocks.items():
                    c = last.get(b)
                    if c is not None and (c[0] == g or reach.has_edge(c[0], g)):
                        at[b] = c[1]
                if len(at) < 2:
                    continue
                cands = set().union(*(gates.under(b) for b in at))
                cands -= gates.of(frozenset(at))
                if not cands:
                    continue
                for k in range(self.arity.get(g, 0)):
                    pick = {b: self._actual(c, g, k) for b, c in at.items()}
                    if len(set(pick.values())) > 1:
                        sel = deciders(succ, cands, lambda t, x, pick=pick: pick.get(x))
                        self.args.setdefault(("g", g, k), set()).update(
                            *(cond(a) for a in sel)
                        )

    @staticmethod
    def _tails(blocks):
        """``{block: (callee, call)}`` of each block whose last effect is a call in tail
        position: no store or call follows it on any path to exit."""
        quiet = {
            b for b, (acc, _) in blocks.items() if not any(e[0] != "load" for e in acc)
        }
        while True:
            drop = {b for b in quiet if any(t not in quiet for t in blocks[b][1])}
            if not drop:
                break
            quiet -= drop
        out = {}
        for b, (acc, succ) in blocks.items():
            eff = [e for e in acc if e[0] != "load"]
            if eff and eff[-1][0] == "call" and all(t in quiet for t in succ):
                out[b] = (eff[-1][1], eff[-1][2])
        return out

    def _actual(self, call, g, k):
        """What call ``call`` passes ``g``'s parameter ``k``: its actual when it calls ``g``,
        else the callee it reaches ``g`` through."""
        fn, _, callee, _, _ = self.calls[call]
        return self.actuals[call][k] if callee == g else ("via", callee, fn)

    def _control(self):
        """Condition sources by effect and function across every copy of each statement."""
        calls = nx.DiGraph()
        calls.add_nodes_from(self.cfg)
        calls.add_edges_from(
            (fn, k)
            for fn, (_, blocks) in self.cfg.items()
            for acc, _ in blocks.values()
            for kind, k, _ in acc
            if kind == "call" and k in self.cfg
        )
        summaries, out = {}, {}
        for root in (f for f in calls if not calls.in_degree(f)):
            for fn in nx.dfs_postorder_nodes(calls, root):
                if fn not in summaries:
                    summaries[fn] = self.control_summary(fn, summaries)
            summary = summaries[root]
            decisions = summary[1] if summary else self.expanded_control(root)
            for target, branches in decisions.items():
                for fn, b in branches:
                    deps = self.conds.get((fn, b))
                    if deps:
                        f = out.setdefault(target, {})
                        f[fn] = f.get(fn, frozenset()) | deps
        return out

    def control_summary(self, fn, summaries):
        """Mandatory effects and deciding branches for a call with a returning continuation.
        Return None to expand recursive or disconnected control flow. A summary
        with None for its mandatory effects represents a non-returning call.
        For such calls preserve the detached continuation, redirect incoming
        edges to a sink and discard effects preceding the call in the block.
        """
        entry, blocks = self.cfg[fn]
        _, gates, _ = self.shape[fn]
        if not gates.live:
            return None, {}
        effects, cuts = defaultdict(list), set()
        for b in gates.live:
            for kind, name, ident in blocks[b][0]:
                if kind == "store" or name == "io_write":
                    effects[b].append(
                        ({("st" if kind == "store" else "io", ident)}, {})
                    )
                elif kind == "call" and name in self.cfg:
                    child = summaries.get(name)
                    if child is None:
                        return None
                    if child[0] is None:
                        cuts.add(b)
                        effects[b].clear()
                    else:
                        effects[b].append(child)
        if cuts:
            blocks = {
                b: ((), [NEVER if t in cuts else t for t in succ])
                for b, (_, succ) in blocks.items()
            }
            blocks[NEVER] = (), []
            gates = Gates(blocks, gates.exits)
        if entry in cuts or entry not in gates.live:
            return None
        if any(
            len(blocks[b][1]) > 1 or effects[b]
            for b in gates.live - gates.reachable(entry)
        ):
            return None
        return _decisions(fn, entry, gates, effects)

    def expanded_control(self, root):
        """Deciding branches per effect with explicit call contexts."""
        blocks, exits, branch, at = self._inlined(root)
        gates, sets = Gates(blocks, exits), {}
        for t, ns in at.items():
            sets.setdefault(frozenset(ns), []).append(t)
        decisions = {}
        for ns, ts in sets.items():
            branches = {branch[a] for a in gates.of(ns)}
            for t in ts:
                decisions[t] = branches
        return decisions

    def _inlined(self, root):
        """``(nodes, exits, branch, at)`` of ``root`` with every call inlined (a recursive
        one not): ``nodes`` ``{node: ((), succ)}``, a node a block's statements between
        calls in one call context; ``branch`` ``{node: (function, block)}`` of the nodes
        ending in a branch; ``at`` ``{target: nodes}`` where each store and ``io_write`` runs.
        """
        nodes, exits, branch, at, ctx = {}, [], {}, {}, iter(range(1 << 30))

        def inline(fn, c, stack, cont):
            entry, blocks = self.cfg[fn]
            for b, (acc, succ) in blocks.items():
                k = 0
                for kind, name, ident in acc:
                    if kind == "store" or name == "io_write":
                        at.setdefault(
                            ("st" if kind == "store" else "io", ident), set()
                        ).add((c, b, k))
                    elif kind == "call" and name in self.cfg and name not in stack:
                        sub = next(ctx)
                        nodes[c, b, k] = (
                            (),
                            [inline(name, sub, stack | {name}, (c, b, k + 1))],
                        )
                        k += 1
                last = (c, b, k)
                if b in self.exits.get(fn, ()):
                    nxt = [cont] if cont else []
                    if cont is None:
                        exits.append(last)
                else:
                    nxt = [(c, t, 0) for t in succ]
                nodes[last] = ((), nxt)
                if len(succ) > 1:
                    branch[last] = (fn, b)
            return (c, entry, 0)

        inline(root, next(ctx), frozenset({root}), None)
        return nodes, exits, branch, at

    def _helper(self, ins):
        ops = list(ins.operands)
        return ins.opcode == "call" and ops and irmodule.helper(ops[-1].name or "")

    def loads(self, deps, stop=frozenset()):
        """The loads and the ``stop`` arguments ``deps`` derive from, through arguments
        (every call's actual) and returns."""
        out, seen, todo = set(), set(), list(deps)
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            if n[0] == "ld" or n in stop:
                out.add(n)
            elif n[0] == "arg":
                todo += self.args.get((n[1], n[2]), ())
            elif n[0] == "garg":
                todo += self.args.get(("g", n[1], n[2]), ())
            elif n[0] == "gret":
                todo += self.rets.get(("g", n[1]), ())
            else:
                todo += self.rets.get(n[1], ())
        return out

    def first(self, fn, key, memo):
        """``load`` when some path from ``fn``'s entry loads cell ``key`` before storing it,
        else ``store`` when one stores it, else None (calls followed)."""
        if fn not in self.cfg:
            return None
        if (fn, key) not in memo:
            memo[fn, key] = None
            memo[fn, key] = self._first(fn, key, memo)
        return memo[fn, key]

    def _first(self, fn, key, memo):
        entry, blocks = self.cfg[fn]
        seen, todo, stored = set(), [entry], False
        while todo:
            b = todo.pop()
            if b in seen:
                continue
            seen.add(b)
            acc, succ = blocks[b]
            hit = None
            for kind, k, _ in acc:
                hit = self.first(k, key, memo) if kind == "call" else k == key and kind
                if hit:
                    break
            if hit == "load":
                return "load"
            stored |= hit == "store"
            todo += [] if hit else succ
        return "store" if stored else None


ENTRY, KEPT = "entry", "kept"


def _join(a, b):
    return {k: a.get(k, {ENTRY}) | b.get(k, {ENTRY}) for k in a.keys() | b.keys()}


def _apply(state, summary):
    out = dict(state)
    for k, defs in summary.items():
        out[k] = set().union(
            *(state.get(k, {ENTRY}) if d == ENTRY else {d} for d in defs)
        )
    return out


class Webs:  # pylint: disable=too-few-public-methods
    """Def-use webs of the cells: which stores' values each load may read, by reaching
    definitions over each function's blocks, a call applying its callee's summary (the stores
    reaching its exit per cell, computed once per function). ``entry``'s live-in values are
    those of earlier calls (``KEPT``)."""

    def __init__(self, flow, entry):
        self.flow, self.summary, self.at, self.sites = flow, {}, {}, {}
        for fn in flow.cfg:
            self._run(fn)
        self.web = self._unite(entry)

    def _run(self, fn):
        if fn in self.summary:
            return self.summary[fn]
        self.summary[fn] = {}
        entry, blocks = self.flow.cfg[fn]
        ins, exits, todo = {entry: {}}, {}, [entry]
        while todo:
            b = todo.pop()
            state = dict(ins[b])
            acc, succ = blocks[b]
            for pos, (kind, k, ident) in enumerate(acc):
                if kind == "load":
                    self.at[ident] = (fn, state.get(k, {ENTRY}))
                elif kind == "store":
                    state[k] = {ident}
                elif k in self.flow.cfg:
                    self.sites.setdefault(k, {})[fn, b, pos] = dict(state)
                    state = _apply(state, self._run(k))
            if not succ:
                exits = _join(exits, state) if exits else state
            for s in succ:
                new = _join(ins[s], state) if s in ins else state
                if ins.get(s) != new:
                    ins[s] = new
                    todo.append(s)
        self.summary[fn] = {k: v for k, v in exits.items() if v != {ENTRY}}
        return self.summary[fn]

    def _unite(self, entry):
        parent = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        memo = {}

        def live(fn, k):
            """Stores (or ``KEPT``) that may reach ``fn``'s entry for cell ``k``."""
            if fn == entry:
                return {KEPT}
            if (fn, k) not in memo:
                memo[fn, k] = set()
                out = set()
                for (caller, _, _), state in self.sites.get(fn, {}).items():
                    for d in state.get(k, {ENTRY}):
                        out |= live(caller, k) if d == ENTRY else {d}
                memo[fn, k] = out
            return memo[fn, k]

        for ident, (fn, defs) in self.at.items():
            k = self.flow.reads[ident][2]
            for d in defs:
                for src in live(fn, k) if d == ENTRY else {d}:
                    parent[find(ident)] = find(
                        (k, KEPT) if src == KEPT else ("st", src)
                    )
        for k, defs in self.summary.get(entry, {}).items():
            for d in defs - {ENTRY}:
                parent[find(("st", d))] = find((k, KEPT))
        for i in range(len(self.flow.stores)):
            find(("st", i))
        groups = {}
        for x in parent:
            groups.setdefault(find(x), []).append(x)
        rep = {}
        for members in groups.values():
            kept = [m for m in members if m[1] == KEPT]
            stores = sorted(m for m in members if m[0] == "st")
            r = kept[0] if kept else stores[0] if stores else members[0]
            rep.update(dict.fromkeys(members, r))
        return rep


def _users(dependencies):
    """Reverse (target, sources) pairs into the targets reached by each source."""
    users = {}
    for target, sources in dependencies:
        for source in sources:
            users.setdefault(source, set()).add(target)
    return users


def _propagator(roots, stores, at):
    """Index loads used as addresses directly or through one stored cell."""
    users = _users(roots.items())
    written = _users(stores)
    indirect = _users(at.items())

    def spread(kind, seeds, label):
        pending, expanded = list(seeds), set()
        while pending:
            source = pending.pop()
            targets = set(users.get(source, ()))
            for cell in written.get(source, ()):
                if cell not in expanded:
                    expanded.add(cell)
                    targets.update(indirect.get(cell, ()))
            for target in targets:
                if target not in kind:
                    kind[target] = label
                    pending.append(target)

    return spread


def classify(text, play="cgen_play"):
    """``{(function, line, column): "event" | "lookup" | "machine"}`` of the reads in IR
    ``text`` by what their addresses derive from: positions ``play`` advances, machine
    positions, or the values read at them (docs/eventlog.md, *Kinds*)."""
    flow = Flow(sroa(text))
    memo = {}
    stores = [(key, flow.loads(deps)) for key, deps in flow.stores]
    positions = {
        key
        for key, deps in stores
        if key[0]
        and any(flow.reads[n][2] == key for n in deps if n in flow.reads)
        and flow.first(play, key, memo) == "load"
    }
    roots = {n: flow.loads(r[3]) for n, r in flow.reads.items()}
    at = {
        n: {flow.reads[d][2] for d in ds if d in flow.reads} for n, ds in roots.items()
    }
    spread = _propagator(roots, stores, at)
    score = {n: "event" for n in at if at[n] & positions}
    spread(score, score, "lookup")
    machines = {
        key
        for key, deps in stores
        if key in positions and any(n in score and key not in at[n] for n in deps)
    }
    events = positions - machines
    kind = {n: "event" for n in at if at[n] & events}
    machine_reads = {n for n in at if n not in kind and at[n] & machines}
    seeds = list(kind)
    kind.update(dict.fromkeys(machine_reads, "machine"))
    spread(kind, seeds, "lookup")
    spread(kind, machine_reads, "machine")
    return {(flow.reads[n][0], *flow.reads[n][1]): k for n, k in kind.items()}
