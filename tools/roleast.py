"""Syntax and local binding indexes for generated C role analysis."""

from collections import defaultdict

from tree_sitter import Language, Parser
import tree_sitter_c

PARSER = Parser(Language(tree_sitter_c.language()))


def field(node, name):
    """Look up an optional grammar field."""
    return node.child_by_field_name(name)


def text(node):
    """Return the spelling of a node or an empty string for a missing field."""
    return node.text.decode() if node else ""


def walk(node):
    """Visit named nodes in source order."""
    yield node
    for child in node.named_children:
        yield from walk(child)


def line(node):
    """Return a one-based source line."""
    return node.start_point.row + 1


def arguments(call):
    """Return actual arguments in parameter order."""
    return [n for n in field(call, "arguments").named_children if not n.is_extra]


def unwrap(node):
    """Remove grouping parentheses while retaining explicit conversions."""
    while node and node.type == "parenthesized_expression":
        node = next(child for child in node.named_children if not child.is_extra)
    return node


def operator(node):
    """Return the operator token."""
    return text(field(node, "operator"))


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
        self.name = text(field(decl, "declarator"))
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
        for part in walk(node):
            self.nodes[part.type].append(part)
            if part.type == "identifier":
                self.ids[text(part)].append(part)
            elif part.type in ("declaration", "parameter_declaration"):
                self.declare(part)
            elif part.type in ("assignment_expression", "update_expression"):
                target = unwrap(field(part, "left") or field(part, "argument"))
                self.writes[text(target)].append(part)
            elif part.type == "pointer_expression":
                self._unsafe.add(text(unwrap(field(part, "argument"))))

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
        decls = self.bindings.get(var, ())
        if len(decls) != 1 or var in self._unsafe:
            return False
        decl = decls[0]
        return (
            text(field(decl, "type")) == "uint8_t"
            and not any(
                child.type in ("storage_class_specifier", "type_qualifier")
                for child in decl.named_children
            )
            and sum(n.start_byte < decl.end_byte for n in self.ids[var]) == 1
        )


def copies(fn):
    """Collect initialized byte snapshots without subsequent assignments."""
    result = {}
    for node in fn.nodes["init_declarator"]:
        name = text(field(node, "declarator"))
        if fn.unique_byte(name) and not fn.writes.get(name):
            result[name] = field(node, "value")
    return result


def functions(source):
    """Yield complete generated functions with offsets into the original source."""
    root = PARSER.parse(source.replace("CGEN_STORAGE", " " * 12).encode()).root_node
    for node in root.named_children:
        if (
            node.type == "function_definition"
            and not node.has_error
            and field(field(node, "declarator"), "parameters")
        ):
            yield Function(node)
