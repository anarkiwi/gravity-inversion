"""Ask every question of a reproduction set, each of its reduced tune, on one or more stacks.

reprocheck.py CONFIG [--stack [LABEL=]CMD | --evidence DIR]...: one line per property and
stack, ``present``, ``absent`` or ``unasked`` with the seconds taken; exits 0 only where every
property not marked informational is absent on every stack (docs/reduce.md).
"""

import argparse
import importlib
import json
import pathlib
import shlex
import subprocess
import sys

#: The command that runs Python on an evidence checkout, as ``--stack`` takes it.
AWSTACK = f"sh {pathlib.Path(__file__).with_name('awstack.sh')} {{}} python3"


def _counts(calls):
    return tuple(calls) if isinstance(calls, list) else calls


def entries(config):
    """``[(name, sid path, question, informational, scope)]`` of the reproduction set at
    path `config`: a JSON list of ``{"name", "sid", "question"}``, `sid` relative to the
    file, with ``"informational": true`` for a property reported and not judged; `scope`
    its ``"scope"`` and ``"calls"`` as ``(mode, calls)`` (sidlifter/runscope.py)."""
    config = pathlib.Path(config)
    rows = json.loads(config.read_text("utf-8"))
    return [
        (
            r["name"],
            config.parent / r["sid"],
            r["question"],
            bool(r.get("informational")),
            (r.get("scope"), _counts(r.get("calls"))),
        )
        for r in rows
    ]


def check(config, label=""):
    """Ask each entry of `config` on the installed stack, tunes shared between questions
    lifted once; a line each. Whether every judged property is absent."""
    ask, runscope = (
        importlib.import_module(f"sidlifter.{m}") for m in ("ask", "runscope")
    )
    predicates = importlib.import_module("jennings_handler.predicates")

    def load(path, scope):
        return ask.Stack(path.read_bytes(), runscope.Asked(*scope))

    return predicates.check(entries(config), load, ask.answer, ask.scope_of, label)


def main(argv=None):
    """Check the set on the installed stack, or on each ``--stack``; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("config", type=pathlib.Path)
    p.add_argument(
        "--stack", action="append", default=[], help="[LABEL=]command running python"
    )
    p.add_argument("--evidence", action="append", default=[], type=pathlib.Path)
    p.add_argument("--label", default="", help="prefix of each line")
    args = p.parse_args(argv)
    for build in args.evidence:
        build = build.resolve()
        args.stack.append(f"{build.name}={AWSTACK.format(shlex.quote(str(build)))}")
    if not args.stack:
        return 0 if check(args.config, args.label) else 1
    clean = True
    for spec in args.stack:
        label, _, command = (
            spec.partition("=") if "=" in spec.split()[0] else ("", "", spec)
        )
        label = label or command
        rest = ["-m", "sidlifter.reprocheck", str(args.config), "--label", f"{label} "]
        line = f"{command} {' '.join(shlex.quote(a) for a in rest)}"
        got = subprocess.run(line, shell=True, check=False, stderr=subprocess.DEVNULL)
        if got.returncode not in (0, 1):
            print(f"{label} could not run (exit {got.returncode})")
        clean &= got.returncode == 0
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
