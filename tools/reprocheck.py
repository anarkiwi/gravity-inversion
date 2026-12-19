"""Ask every question of a reproduction set, each of its reduced tune, on one or more stacks.

reprocheck.py CONFIG [--stack [LABEL=]CMD | --awhbitahl DIR]...: one line per property and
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
import time

#: The word printed for each exit status of tools/ask.py, and the status of yes.
WORDS = ("present", "absent", "unasked")
ABSENT = 1
#: The command that runs Python on an awhbitahl checkout, as ``--stack`` takes it.
AWSTACK = f"sh {pathlib.Path(__file__).with_name('awstack.sh')} {{}} python3"


def _counts(calls):
    return tuple(calls) if isinstance(calls, list) else calls


def entries(config):
    """``[(name, sid path, question, informational, scope)]`` of the reproduction set at
    path `config`: a JSON list of ``{"name", "sid", "question"}``, `sid` relative to the
    file, with ``"informational": true`` for a property reported and not judged; `scope`
    its ``"scope"`` and ``"calls"`` as ``(mode, calls)`` (tools/runscope.py)."""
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
    ask, runscope = (importlib.import_module(m) for m in ("ask", "runscope"))
    stacks, clean = {}, True
    for name, sid, question, informational, scope in entries(config):
        start = time.monotonic()
        try:
            if (sid, scope) not in stacks:
                stacks[sid, scope] = ask.Stack(sid.read_bytes(), runscope.Asked(*scope))
            stack = stacks[sid, scope]
            status, line, _ = ask.answer(stack, question)
            line += f"; scope {ask.scope_of(stack)}"
        except OSError as e:
            status, line = ask.UNASKED, f"unasked {question}: {e}"
        taken = time.monotonic() - start
        clean &= informational or status == ABSENT
        name += " [informational]" if informational else ""
        found = line.split(": ", 1)[-1]
        text = f"{label}{name}: {WORDS[status]} ({taken:.1f}s) {question}: {found}"
        print(text, flush=True)
    return clean


def main(argv=None):
    """Check the set on the installed stack, or on each ``--stack``; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("config", type=pathlib.Path)
    p.add_argument(
        "--stack", action="append", default=[], help="[LABEL=]command running python"
    )
    p.add_argument("--awhbitahl", action="append", default=[], type=pathlib.Path)
    p.add_argument("--label", default="", help="prefix of each line")
    args = p.parse_args(argv)
    for build in args.awhbitahl:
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
        rest = [__file__, str(args.config), "--label", f"{label} "]
        line = f"{command} {' '.join(shlex.quote(a) for a in rest)}"
        got = subprocess.run(line, shell=True, check=False, stderr=subprocess.DEVNULL)
        if got.returncode not in (0, 1):
            print(f"{label} could not run (exit {got.returncode})")
        clean &= got.returncode == 0
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
