"""Identify guarded cursor transfers in generated C and name their positions."""

from collections import defaultdict

from sidlifter.csyntax import PARSER, field, text


def walk(node):
    """Visit a subtree in source order."""
    yield node
    for child in node.named_children:
        yield from walk(child)


def reachable(edges, starts):
    """Vertices on any path from the starts, themselves included."""
    seen = set()
    todo = list(starts)
    while todo:
        v = todo.pop()
        if v not in seen:
            seen.add(v)
            todo.extend(edges.get(v, ()))
    return seen


def line(node):
    """One-based source location."""
    return node.start_point.row + 1


def offset(expr, var):
    """Recognize a direct copy or an additive constant."""
    if text(expr) == var:
        return 0
    if expr.type == "binary_expression" and text(field(expr, "left")) == var:
        value = field(expr, "right")
        op = text(field(expr, "operator"))
        if op in ("+", "-") and value.type == "number_literal":
            return int(text(value).rstrip("uUlL"), 0) * (1 if op == "+" else -1)
    return None


def branches(node, stop):
    """Identify shared branches by syntax location, even for identical predicates."""
    result = []
    while node.parent and node != stop:
        parent = node.parent
        if parent.type == "if_statement":
            result.append((parent.start_byte, node.type != "else_clause"))
        node = parent
    return result[::-1]


def guards(node, stop):
    """Record enclosing branches and loop headers without unrolling."""
    path = []
    while node.parent and node != stop:
        parent = node.parent
        if parent.type == "case_statement":
            path.append("case " + (text(field(parent, "value")) or "default"))
        if parent.type == "if_statement":
            path.append(
                ("!" if node.type == "else_clause" else "")
                + text(field(parent, "condition"))
            )
        if parent.type in ("for_statement", "while_statement", "do_statement"):
            path.append(f"loop@{line(parent)}")
        node = parent
    return path[::-1]


def arguments(call):
    """Return actual arguments in parameter order."""
    return [n for n in field(call, "arguments").named_children if not n.is_extra]


def reader(node, var):
    """A subscript or generated memory accessor using a position."""
    if node.type == "subscript_expression":
        expr = field(node, "index")
    elif node.type == "call_expression" and text(field(node, "function")).startswith(
        ("rdC", "CGEN_IX")
    ):
        expr = field(node, "arguments")
    else:
        return False
    return any(n.type == "identifier" and text(n) == var for n in walk(expr))


def ungroup(node):
    """Remove grouping parentheses while retaining explicit conversions."""
    while node and node.type == "parenthesized_expression":
        node = next(child for child in node.named_children if not child.is_extra)
    return node


def _identifier(decl):
    """Find the binding name even when a pointer or array shadows a scalar."""
    while decl and decl.type != "identifier":
        decl = field(decl, "declarator") or next(
            (n for n in decl.named_children if not n.is_extra), None
        )
    return text(decl)


class Function:
    """Index identifiers, declarations and writes in a single function."""

    def __init__(self, node):
        decl = field(node, "declarator")
        self.params = [
            _identifier(field(param, "declarator"))
            for param in field(decl, "parameters").named_children
            if param.type == "parameter_declaration" and field(param, "declarator")
        ]
        self.nodes = defaultdict(list)
        self.bindings = defaultdict(list)
        self.ids = defaultdict(list)
        self.writes = defaultdict(list)
        self._unsafe = set()
        self.reads = defaultdict(list)
        for part in walk(node):
            self.nodes[part.type].append(part)
            if part.type == "identifier":
                self.ids[text(part)].append(part)
            elif part.type in ("declaration", "parameter_declaration"):
                self.declare(part)
            elif part.type in ("assignment_expression", "update_expression"):
                target = ungroup(field(part, "left") or field(part, "argument"))
                self.writes[text(target)].append(part)
            elif part.type == "pointer_expression":
                self._unsafe.add(text(ungroup(field(part, "argument"))))

            elif part.type in ("subscript_expression", "call_expression"):
                for var in {text(x) for x in walk(part) if x.type == "identifier"}:
                    if reader(part, var):
                        self.reads[var].append(part)

    @property
    def name(self):
        """Generated function name."""
        decl = field(self.nodes["function_definition"][0], "declarator")
        return text(field(decl, "declarator"))

    @property
    def body(self):
        """Return the outermost compound statement."""
        return self.nodes["compound_statement"][0]

    def declare(self, node):
        """Index each declarator independently, preserving pointer and array names."""
        for decl in node.children_by_field_name("declarator"):
            name = _identifier(decl)
            self.bindings[name].append(node)
            target = (
                field(decl, "declarator") if decl.type == "init_declarator" else decl
            )
            if target.type != "identifier":
                self._unsafe.add(name)

    def unique_byte(self, var):
        """Require an unescaped automatic byte with an unambiguous definition."""
        return self.unique_scalar(var, "uint8_t")

    def unique_scalar(self, var, ctype):
        """Require an unescaped automatic scalar of the given integer type."""
        decls = self.bindings.get(var, ())
        if len(decls) != 1 or var in self._unsafe:
            return False
        decl = decls[0]
        return (
            text(field(decl, "type")) == ctype
            and not any(
                child.type in ("storage_class_specifier", "type_qualifier")
                for child in decl.named_children
            )
            and sum(n.start_byte < decl.end_byte for n in self.ids[var]) == 1
            and (
                decl.type == "parameter_declaration"
                or all(n.end_byte <= decl.parent.end_byte for n in self.ids[var])
            )
        )

    def transfers(self, var, start, end):
        """Summarize constant steps, redirects and calls returning a new position."""
        events = []
        for n in self.writes[var]:
            if not start < n.start_byte < end:
                continue
            event = {
                "line": line(n),
                "guards": guards(n, self.body),
                "branches": branches(n, self.body),
            }
            op = text(field(n, "operator"))
            if n.type == "update_expression":
                event["stride"] = 1 if op == "++" else -1
            elif op == "=":
                rhs = field(n, "right")
                step = offset(rhs, var)
                if step is not None:
                    event["stride"] = step
                elif reader(rhs, var):
                    event["redirect"] = text(rhs)
                elif rhs.type == "call_expression" and var in map(text, arguments(rhs)):
                    event["callee"] = text(field(rhs, "function"))
                    event["argument"] = list(map(text, arguments(rhs))).index(var)
                else:
                    return []
            else:
                return []
            events.append(event)
        return events

    def summary(self, index):
        """Summarize single-exit helpers passing through a byte parameter."""
        returns = self.nodes["return_statement"]
        if (
            index >= len(self.params)
            or len(returns) != 1
            or not returns[0].named_children
        ):
            return None
        var = self.params[index]
        ret = returns[0]
        step = offset(ret.named_children[0], var)
        events = self.transfers(var, self.body.start_byte, ret.start_byte)
        if (
            step is None
            or not self.unique_byte(var)
            or not self.reads[var]
            or not events
            or any("stride" not in e for e in events)
        ):
            return None
        return {"parameter": var, "updates": events, "return_stride": step}

    def streams(self, functions):
        """Pair loads and writebacks within a lexical block."""
        for d in self.nodes["init_declarator"]:
            cell = field(d, "value")
            var = text(field(d, "declarator"))
            if (
                not cell
                or cell.type != "subscript_expression"
                or not self.unique_byte(var)
            ):
                continue
            stores = [n for n in self.writes[text(cell)] if n.start_byte > d.end_byte]
            if not stores:
                continue
            store = stores[0]
            if (
                store.parent.parent != d.parent.parent
                or text(field(store, "operator")) != "="
            ):
                continue
            step = offset(field(store, "right"), var)
            reads = [
                line(n)
                for n in self.reads[var]
                if d.end_byte < n.start_byte < store.start_byte
            ]
            events = self.transfers(var, d.end_byte, store.start_byte)
            if step is None or not reads or not events:
                continue
            if not resolve(events, functions):
                continue
            yield {
                "function": self.name,
                "cell": text(cell),
                "position": var,
                "load": line(d),
                "reads": reads,
                "updates": events,
                "store": line(store),
                "final_stride": step,
            }

    def rings(self):
        """Identify masked table positions whose old value feeds the update."""
        for key, writes in self.writes.items():
            for n in writes:
                rhs = field(n, "right")
                if not rhs or text(field(rhs, "operator")) != "&":
                    continue
                mask = field(rhs, "right")
                if (
                    mask.type != "number_literal"
                    or field(n, "left").type != "subscript_expression"
                ):
                    continue
                size = int(text(mask).rstrip("uUlL"), 0) + 1
                if (
                    size <= 1
                    or size & (size - 1)
                    or not any(text(x) == key for x in walk(field(rhs, "left")))
                ):
                    continue
                reads = [
                    line(x)
                    for x in self.nodes["subscript_expression"]
                    if x.start_byte < n.start_byte and text(field(x, "index")) == key
                ]
                if reads:
                    yield {
                        "function": self.name,
                        "cell": key,
                        "store": line(n),
                        "reads": reads,
                        "modulus": size,
                    }


def resolve(events, functions):
    """Attach the actual argument's callee transfer to the caller."""
    for event in events:
        if "callee" in event:
            fn = functions.get(event["callee"])
            if not fn or not (summary := fn.summary(event["argument"])):
                return False
            event["summary"] = summary
    return True


def parse(source):
    """Only analyze syntactically complete function bodies."""
    root = PARSER.parse(source).root_node
    funcs = [
        Function(n)
        for n in root.named_children
        if n.type == "function_definition"
        and not field(n, "body").has_error
        and field(field(n, "declarator"), "parameters")
    ]
    return root, {f.name: f for f in funcs}


def terminal(node):
    """Only accept an unconditional final statement in a block."""
    while node.type == "compound_statement" and node.named_children:
        node = node.named_children[-1]
    return node.type
