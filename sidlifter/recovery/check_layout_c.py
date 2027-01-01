"""Compare expanded C syntax while undoing scoped alpha-renames."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tqdm import tqdm
from sidlifter.recovery.traversal import PARSER, field, text


def fingerprint(path, local, host):
    """Compare operator and operand trees including file-level declarations."""
    flags = ["-DCGEN_HOST"] if host else []
    body = subprocess.check_output(["gcc", "-E", "-P", "-Ic64", *flags, path])
    root = PARSER.parse(body).root_node
    if root.has_error:
        raise ValueError(f"Cannot canonicalize {path}")
    digest = sha256()

    def emit(node, names):
        if node.type == "function_definition":
            name = text(field(field(node, "declarator"), "declarator"))
            names = {v: k for k, v in local.get(name, {}).items()}
        if node.type == "parenthesized_expression":
            emit(node.named_children[0], names)
            return
        digest.update(b"(" + node.type.encode() + b":")
        if node.child_count:
            for child in node.children:
                emit(child, names)
        else:
            digest.update(
                names.get(text(node), text(node)).encode()
                if node.type == "identifier"
                else node.text
            )
        digest.update(b")")

    emit(root, {})
    return digest.hexdigest()


def check(before, after):
    """Save both fingerprints for every generated lift in each preprocessor mode."""
    bindings = json.loads((after / "bindings.json").read_bytes())
    rows = {}
    for key, plan in tqdm(bindings.items(), unit="pair"):
        rows[key] = {}
        for mode, host in [("host", True), ("default", False)]:
            left = fingerprint(before / key / "lift.c", {}, host)
            right = fingerprint(after / key / "lift.c", plan["locals"], host)
            rows[key][mode] = [left, right]
    (after / "syntax.json").write_text(json.dumps(rows, indent=2), encoding="ascii")
    return [key for key, row in rows.items() if any(a != b for a, b in row.values())]


if __name__ == "__main__":
    print(check(*map(Path, sys.argv[1:])))
