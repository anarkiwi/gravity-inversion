"""Project one iteration of a command decoder onto its cursor updates."""

from sidlifter.recovery.traversal import field, line, text, walk


def _outcome(node):
    if node.type in ("continue_statement", "break_statement"):
        return node.type.split("_")[0]
    if node.type == "expression_statement":
        expr = node.named_children[0]
        if expr.type == "call_expression" and text(field(expr, "function")) == "trap":
            return "trap"
    return None


def project(fn, row):
    """Record dispatch predicates and the amount consumed on each loop edge."""
    headers = {
        g for event in row["updates"] for g in event["guards"] if g.startswith("loop@")
    }
    if len(headers) != 1:
        return None
    loops = [n for n in fn.nodes["for_statement"] if f"loop@{line(n)}" in headers]
    if len(loops) != 1 or any(
        field(loops[0], k) for k in ("initializer", "condition", "update")
    ):
        return None
    body = field(loops[0], "body")
    if body.type != "compound_statement" or any(
        n.type
        in (
            "goto_statement",
            "switch_statement",
            "return_statement",
            "for_statement",
            "while_statement",
            "do_statement",
        )
        for n in walk(body)
    ):
        return None
    steps = {event["line"]: event.get("stride") for event in row["updates"]}
    if None in steps.values() or len(steps) != len(row["updates"]):
        return None
    return _dispatch(body, steps, row["final_stride"])


def _dispatch(body, steps, writeback):
    paths = []
    remaining = []
    for stmt in body.named_children:
        if stmt.type == "if_statement":
            test = text(field(stmt, "condition"))
            arm = field(stmt, "consequence")
            if field(stmt, "alternative") or arm.type != "compound_statement":
                return None
            block = arm.named_children
            if (
                not block
                or not (exit_kind := _outcome(block[-1]))
                or any(
                    n.type == "if_statement" or (_outcome(n) and n != block[-1])
                    for n in walk(arm)
                )
            ):
                return None
            stride = sum(steps.pop(line(n), 0) for n in block)
            paths.append(
                {"when": [*remaining, test], "edge": exit_kind, "stride": stride}
            )
            remaining.append("!" + test)
        elif line(stmt) in steps:
            if stmt != body.named_children[-1]:
                return None
            paths.append(
                {"when": remaining, "edge": "continue", "stride": steps.pop(line(stmt))}
            )
        elif _outcome(stmt):
            return None
    if steps or not paths or paths[-1]["when"] != remaining:
        return None
    return {"paths": paths, "writeback": writeback}
