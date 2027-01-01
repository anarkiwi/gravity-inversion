"""Connect byte definitions to their reachable reads in generated C."""

from collections import defaultdict
from sidlifter.csyntax import numbered
from sidlifter.recovery.arithmetic_roles import Arithmetic
from sidlifter.recovery.global_roles import Flow, emit
from sidlifter.recovery.index_flow import operator
from sidlifter.recovery.record_fields import unwrap
from sidlifter.recovery.traversal import field, line, text, walk


class Graph:
    """Statement successors with explicit loop and switch targets."""

    def __init__(self, fn):
        self.edges = {}
        self.labels = {
            text(field(n, "label")): n for n in fn.nodes["labeled_statement"]
        }
        self.entry = self.build(fn.body, None, None, None)
        self.owner = {
            n: block
            for block in self.edges
            if block.type not in ("labeled_statement", "for_statement")
            for n in walk(block)
            if n.type == "identifier"
        }

    def link(self, node, *targets):
        """Record successors and return the entry point."""
        self.edges[node] = tuple(t for t in targets if t is not None)
        return node

    def sequence(self, nodes, end, stop, again):
        """Build a statement list from its continuation."""
        for n in reversed(nodes):
            end = self.build(n, end, stop, again)
        return end

    def switch(self, node, end, again):
        """Dispatch to each case and preserve fallthrough."""
        cases = field(node, "body").named_children
        targets = []
        fall = end
        default = False
        for case in reversed(cases):
            if case.type == "comment":
                continue
            if case.type != "case_statement":
                raise ValueError("unsupported switch body")
            value = field(case, "value")
            default |= value is None
            fall = self.sequence(
                [c for c in case.named_children if c != value], fall, end, again
            )
            targets.append(fall)
        if not default:
            targets.append(end)
        return self.link(field(node, "condition"), *targets)

    def loop(self, node, end):
        """Route continue through the update or condition."""
        cond = field(node, "condition")
        head = cond or node
        step = field(node, "update")
        again = self.link(step, head) if step else head
        body = self.build(field(node, "body"), again, end, again)
        self.link(head, body, end if cond else None)
        init = field(node, "initializer")
        if init:
            return self.link(init, head)
        return body if node.type == "do_statement" else head

    def build(self, node, end, stop, again):
        """Build successors for a structured statement."""
        kind = node.type
        if kind in ("compound_statement", "else_clause"):
            return self.sequence(node.named_children, end, stop, again)
        if kind == "if_statement":
            yes = self.build(field(node, "consequence"), end, stop, again)
            alt = field(node, "alternative")
            no = self.build(alt, end, stop, again) if alt else end
            return self.link(field(node, "condition"), yes, no)
        if kind == "switch_statement":
            return self.switch(node, end, again)
        if kind in ("for_statement", "while_statement", "do_statement"):
            return self.loop(node, end)
        if kind == "labeled_statement":
            return self.link(
                node, self.sequence(node.named_children[1:], end, stop, again)
            )
        if kind == "goto_statement":
            end = self.labels[text(field(node, "label"))]
        if kind.startswith("preproc") or kind == "ERROR":
            raise ValueError("unresolved control flow")
        return self.link(
            node,
            {
                "return_statement": None,
                "break_statement": stop,
                "continue_statement": again,
            }.get(kind, end),
        )

    def reachable(self, start, kills):
        """Follow each definition to the next write, including its RHS reads."""
        todo = [start] if start else []
        seen = set()
        while todo:
            node = todo.pop()
            if node not in seen:
                seen.add(node)
                yield node
                if node not in kills:
                    todo.extend(self.edges[node])


def definitions(fn, var, cfg):
    """Reject embedded writes whose order or execution is conditional."""
    decl = fn.bindings[var][0]
    stores = {}
    if decl.type == "declaration":
        stores[decl] = next(
            n
            for n in fn.ids[var]
            if n.parent == decl
            or (
                n.parent.type == "init_declarator"
                and field(n.parent, "declarator") == n
                and n.parent.parent == decl
            )
        )
    for expr in fn.writes[var]:
        lhs = unwrap(field(expr, "left") or field(expr, "argument"))
        block = cfg.owner.get(lhs)
        if block != expr and (
            not block or block.type != "expression_statement" or expr.parent != block
        ):
            return {}
        stores[block] = lhs
    return stores


class BranchFlow(Flow):
    """Version mutable locals by write and join versions at reads."""

    def __init__(self, source, header, arrays=None):
        super().__init__(source, header, arrays)
        self.versions = {}
        self.bindings = defaultdict(dict)

    def key(self, fn, node):
        return self.versions.get(unwrap(node)) or super().key(fn, node)

    def bind(self, fn, cfg, var, live):
        """Link reachable reads to each distinct write."""
        stores = definitions(fn, var, cfg)
        if not stores:
            return
        reads = defaultdict(list)
        for n in fn.ids[var]:
            block = cfg.owner.get(n)
            if block in live and n != stores.get(block):
                reads[block].append(n)
        starts = []
        if var in fn.params:
            param = (fn.name, var)
            self.locals[fn.name][var] = param
            starts.append((param, cfg.entry))
        for block, lhs in stores.items():
            if block in live:
                key = (fn.name, var, lhs.start_byte)
                self.versions[lhs] = key
                starts.extend((key, target) for target in cfg.edges[block])
        for key, start in starts:
            for block in cfg.reachable(start, stores):
                for use in reads.get(block, ()):
                    self.connect(
                        key,
                        self.versions.setdefault(use, (fn.name, var, use.start_byte)),
                    )

        if numbered(var, "v") and stores.keys() <= live:
            self.record_sites(fn, var, stores, cfg)

    def record_sites(self, fn, var, stores, cfg):
        """Exclude a bare declaration only if its value cannot reach a read."""
        sites = {}
        if var in fn.params:
            sites[fn.ids[var][0]] = (fn.name, var)
        for block, lhs in stores.items():
            key = self.versions[lhs]
            if block.type == "declaration" and lhs.parent == block:
                if self.graph.forward.get(key) or any(
                    dest in stores and operator(stores[dest].parent) != "="
                    for start in cfg.edges[block]
                    for dest in cfg.reachable(start, stores)
                ):
                    return
                continue
            sites[lhs] = key
        self.bindings[fn.name][var] = sites

    def local_roles(self, fn, evidence):
        """Require every definition of a mutable byte to agree on its role."""
        result = super().local_roles(fn, evidence)
        for var, sites in sorted(self.bindings[fn.name].items()):
            versions = [
                {
                    "line": line(lhs),
                    "column": lhs.start_point.column + 1,
                    **(evidence(key) or {}),
                }
                for lhs, key in sites.items()
            ]
            if not any("role" in v for v in versions):
                continue
            roles = {v.get("role") for v in versions}
            result[var] = {
                "role": next(iter(roles)) if len(roles) == 1 else None,
                "definitions": versions,
                **{
                    kind: sorted({item for v in versions for item in v.get(kind, ())})
                    for kind in ("uses", "origins")
                },
            }
        return result

    def prepare(self):
        super().prepare()
        for fn in self.funcs.values():
            self._index(fn)

    def _index(self, fn):
        variables = [
            v
            for v in fn.bindings
            if v.isidentifier() and fn.unique_byte(v) and fn.writes[v]
        ]
        if variables:
            try:
                cfg = Graph(fn)
            except (ValueError, KeyError):
                pass
            else:
                live = set(cfg.reachable(cfg.entry, ()))
                for var in variables:
                    self.bind(fn, cfg, var, live)


def rewrite(source, header, arrays=None):
    """Use branch-sensitive evidence for both byte transfers and arithmetic."""
    flow = BranchFlow(source, header, arrays)
    arithmetic = Arithmetic(flow)
    roles = flow.infer(include_locals=True)
    extra = arithmetic.infer(roles)
    return emit(source, header, flow, extra | roles)
