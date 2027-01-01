"""Outline the lifted player's stores and device writes without moving their guards."""

import bisect
from collections import defaultdict
import os

from sidlifter import (
    cflow,
    costs,
    csyntax,
    flowgraph,
    machineflow,
    machineorder,
)


def _discarded(unit, n):
    while n.get("id") in unit.parent:
        parent = unit.parent[n["id"]]
        if parent.get("opcode") == ",":
            if parent["inner"][0] is n:
                return True
        elif parent.get("kind") != "ParenExpr":
            break
        n = parent
    return False


def _statement(n, parent):
    """A statement at a body, control arm or label, excluding the condition itself."""
    if not parent or n.get("kind") in (
        "CompoundStmt",
        "CaseStmt",
        "DefaultStmt",
        "NullStmt",
        "LabelStmt",
    ):
        return False
    kind = parent.get("kind")
    if kind == "CompoundStmt":
        return True
    if kind == "IfStmt":
        return parent["inner"][0] is not n
    if kind == "DoStmt":
        return parent["inner"][0] is n
    return (
        kind
        in (
            "LabelStmt",
            "CaseStmt",
            "DefaultStmt",
            "WhileStmt",
            "ForStmt",
            "SwitchStmt",
        )
        and parent["inner"][-1] is n
    )


def _statements(unit, fn, locations, outlined):
    """Attribute each IR location to its innermost AST statement."""
    rows = []
    for n, parent in costs.walk(unit.body(fn)):
        if _statement(n, parent):
            start, end = unit.span(n)
            rows.append((start, end, n))
    owners = defaultdict(set)
    pending = iter(rows)
    current = next(pending, None)
    active = []
    for offset, names in sorted(locations):
        while current and current[0] <= offset:
            active.append(current)
            current = next(pending, None)
        while active and active[-1][1] <= offset:
            active.pop()
        if active:
            owners[active[-1][0]].update(names)
    for start, _, n in rows:
        if start not in outlined:
            yield start, n, owners[start]


def _schedule(unit, changes, users):
    """Control and local statements left in the scheduler, annotated by dataflow."""
    outlined = {b for b, _, _ in changes}
    lines = csyntax.line_starts(unit.text)
    locations = defaultdict(list)
    for (fn, line, col), names in users.items():
        if line and col:
            locations[fn].append((lines[line - 1] + col - 1, names))
    for fn in sorted(unit.reach("cgen_play")):
        for b, n, names in _statements(unit, fn, locations[fn], outlined):
            if n["kind"] == "DeclStmt" and not names:
                for var in n["inner"]:
                    names.update(users.get((fn, 0, var["name"]), ()))
            line = bisect.bisect_right(lines, b)
            yield {
                "function": fn,
                "line": line,
                "column": b - lines[line - 1] + 1,
                "kind": n["kind"],
                "candidates": sorted(names),
            }


def _update(n):
    """Whether ``n`` steps a place, its value the stepped one."""
    prefix = n.get("opcode") in ("++", "--") and not n.get("isPostfix")
    return prefix or n.get("kind") == "CompoundAssignOperator"


def _within(unit, n, nodes):
    """Whether an ancestor of ``n`` is one of ``nodes`` (ids)."""
    while (n := unit.parent.get(n["id"])) and "id" in n:
        if n["id"] in nodes:
            return True
    return False


def _effects(unit, fn):
    """Updates whose value the control skeleton discards, and the steps it reads."""
    found = set()
    for n, parent in costs.walk(unit.body(fn)):
        if _statement(n, parent) or _discarded(unit, n):
            effect = (
                n.get("kind") == "CallExpr"
                and costs.callee(n) == "io_write"
                or n.get("opcode") in cflow.ASSIGNS
                or n.get("kind") == "CompoundAssignOperator"
            )
        else:
            effect = _update(n) and not _within(unit, n, found)
        if effect:
            found.add(n["id"])
            yield n


def _variables(unit, node, arrays):
    """Free locals and references to globals, keeping the spelled names of array views."""
    captures = {}
    state = {}
    locals_at = {}
    for n, _ in costs.walk(node):
        ref = n.get("referencedDecl", {})
        if ref.get("kind") not in ("VarDecl", "ParmVarDecl"):
            continue
        name = ref["name"]
        if ref["id"] not in unit.globals:
            captures[name] = ref["type"]["qualType"]
            loc = n["range"]["begin"]
            pos = loc.get("spellingLoc", loc)["offset"]
            if unit.text[pos : pos + len(name)] != name:
                raise ValueError(f"cannot locate free variable {name}")
            locals_at[pos] = name
        else:
            token = unit.src(n)
            if token == name or csyntax.state_array(token, arrays):
                state[unit.span(n)] = token
    return captures, state, locals_at


def _arithmetic(node):
    """Value arithmetic, excluding address calculations in array subscripts."""
    if node.get("kind") == "ArraySubscriptExpr":
        return False
    if node.get("opcode") in ("+", "-", "++", "--", "+=", "-="):
        return True
    children = node.get("inner", ())
    if node.get("opcode") == "=":
        children = children[1:]
    return any(_arithmetic(c) for c in children)


def _kind(effect, node):
    if effect["output"]:
        return "write"
    own = effect["target"] in effect["sources"]
    if own and _arithmetic(node):
        if any(x != effect["target"] for x in effect["sources"]):
            return "modulate"
        return "step"
    if effect["tables"]:
        return "load"
    return "update" if own else "restart"


def _guards(unit, node):
    guards = []
    while node["id"] in unit.parent:
        parent = unit.parent[node["id"]]
        kind = parent.get("kind")
        children = parent.get("inner", [])
        if kind == "IfStmt" and children[0] is not node:
            cond = unit.src(children[0])
            guards.append(cond if children[1] is node else f"!({cond})")
        elif kind in ("CaseStmt", "SwitchStmt", "WhileStmt"):
            guards.append(f"{kind[:-4].lower()} {unit.src(children[0])}")
        elif kind == "DefaultStmt":
            guards.append("default")
        elif kind == "ForStmt" and children[2]:
            guards.append(unit.src(children[2]))
        elif parent.get("opcode") in ("&&", "||") and children[1] is node:
            cond = unit.src(children[0])
            guards.append(cond if parent["opcode"] == "&&" else f"!({cond})")
        node = parent
    return guards[::-1]


def _commands(unit, effects):
    lines = csyntax.line_starts(unit.text)
    commands = defaultdict(list)
    for key, es in effects.items():
        fn, line, col = key
        if not line or not col:
            raise ValueError(f"missing source position for {fn}")
        commands[fn].append((lines[line - 1] + col - 1, es))
    for fn in sorted(commands):
        spans = []
        for node in _effects(unit, fn):
            b, end = unit.span(node)
            if (
                "expansionLoc" in node["range"]["end"]
                and unit.text[end : end + 1] == "("
            ):
                end = unit.extent(node)[1] - 1
            spans.append((b, end, node))
        spans.sort(key=lambda item: item[:2])
        starts = [b for b, _, _ in spans]
        matched = defaultdict(list)
        for offset, es in sorted(commands[fn]):
            i = bisect.bisect_right(starts, offset) - 1
            if i < 0 or offset >= spans[i][1]:
                raise ValueError(
                    f"embedded effect at {fn} {unit.text[offset:offset+32]!r}"
                )
            matched[i].extend(es)
        for i, es in matched.items():
            b, end, node = spans[i]
            owner = machineflow.owner(m for e in es for m in e["candidates"])
            for e in es:
                e.update(
                    owner=owner,
                    kind=_kind(e, node),
                    statement=unit.text[b:end],
                    conditions=_guards(unit, node),
                )
            yield owner, b, end, node, es


class Step:
    """A machine's aliased state and its transitions, with typed inputs from the scheduler."""

    def __init__(self, owner, arrays=None):
        self.name = "step_" + owner
        self.arrays = arrays
        self.fields = {}
        self.args = []
        self.cases = []

    def add(self, unit, node, statement):
        """The scheduler call in place of this transition."""
        i = len(self.cases)
        params, refs, locals_at = _variables(unit, node, self.arrays)
        begin, _ = unit.span(node)
        edits = [
            (pos - begin, pos - begin + len(name), f"(*in.t{i}.{name})")
            for pos, name in locals_at.items()
        ]
        for (b, end), token in refs.items():
            field = self.fields.setdefault(token, f"cell{len(self.fields)}")
            edits.append(
                (
                    b - begin,
                    end - begin,
                    (
                        f"({self.name}_state.{field})"
                        if csyntax.state_array(token, self.arrays)
                        else f"(*{self.name}_state.{field})"
                    ),
                )
            )
        body = cflow.rewrite(statement, edits)
        args = ",".join("&" + name for name in params) or "0"
        decl = (
            " ".join(f"{ty} *{p};" for p, ty in params.items())
            or "unsigned char unused;"
        )
        self.args.append(f"  struct {{ {decl} }} t{i};")
        self.cases.append(
            f"  case {i}: return {body};"
            if _update(node)
            else f"  case {i}: {{ {body}; return 0; }}"
        )
        return f"{self.name}({i}, (union {self.name}_args){{.t{i}={{{args}}}}})"

    def render(self):
        """Declarations before the scheduler, body after its helper definitions."""
        name = self.name
        union = f"union {name}_args"
        prototype = f"static inline unsigned char {name}(unsigned site, {union} in)"
        before = [union + " {", *self.args, "};", prototype + ";"]
        fields = []
        init = []
        for token, field in self.fields.items():
            index = "[0]" if csyntax.state_array(token, self.arrays) else ""
            ptr = f"&{token}{index}"
            fields.append(f"  __typeof__({ptr}) {field};")
            init.append(ptr)
        after = []
        if fields:
            after = [
                f"static const struct {name}_state {{",
                *fields,
                f"}} {name}_state={{{', '.join(init)}}};",
            ]
        after.extend(
            [
                prototype + " {",
                "  (void)in;",
                "  switch(site) {",
                *self.cases,
                "  }",
                "  return 0;",
                "}",
            ]
        )
        return before, after


def outline(path, effects, users, arrays=None):
    """Emit one switch per family and keep the control skeleton in the same call tree."""
    text = path.read_text(encoding="utf8")
    unit = cflow.Unit(
        text,
        costs.ast(
            path,
            [flowgraph.DRIVER],
            cc=os.environ.get("CLANG", "clang"),
            defines=["CGEN_HOST"],
        ),
        {},
    )
    steps = {}
    transitions = []
    changes = []
    for owner, b, end, node, es in _commands(unit, effects):
        step = steps.setdefault(owner, Step(owner, arrays))
        for e in es:
            e["site"] = len(step.cases)
        transitions.append((node, f"{owner}:{len(step.cases)}"))
        call = step.add(unit, node, text[b:end])
        changes.append((b, end, call + "\n" * text.count("\n", b, end)))
    changes.sort()
    if any(b < prev_end for (_, prev_end, _), (b, _, _) in zip(changes, changes[1:])):
        raise ValueError("nested transition sites overlap")
    return (
        _emit(unit, steps, changes),
        steps,
        list(_schedule(unit, changes, users)),
        machineorder.order(unit, transitions),
    )


def _emit(unit, steps, changes):
    before, after = [], []
    for step in steps.values():
        decl, body = step.render()
        before.extend(decl)
        after.extend(body)
    spans = [unit.span(unit.fns[fn]) for fn in unit.reach("cgen_play")]
    first = min(b for b, _ in spans)
    last = max(e for _, e in spans)
    line = unit.text.count("\n", 0, first) + 1
    changes = changes + [(first, first, "\n".join(before + [f"#line {line}", ""]))]
    changes.append((last, last, "\n".join(["", *after, ""])))
    return cflow.rewrite(unit.text, changes)
