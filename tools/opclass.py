"""Roles of every 6502/6510 opcode in the lift procedure, from deity_informant_6502's opcode roles.

`roles` reads each opcode's :func:`deity_informant_analysis.flow.semantics.role` for memory and
stack
accesses, registers and flags written and read, and control; `facts` maps those roles to the
T1-T7 steps (docs/constructs.md) whose facts the opcode can produce."""

import argparse

from deity_informant_analysis.flow.semantics import role
from deity_informant_6502.isa import ILLEGAL_OPCODES, MODE_LEN

FLAGS = frozenset("CZIDVN")
UNSTABLE = frozenset(("ANE", "LXA", "SHA", "SHX", "SHY", "TAS"))
#: The controls that push or pull the stack themselves.
STACKED = frozenset(("jsr", "rts", "rti", "brk"))


def roles(op):
    """{"mnemonic", "mode", "illegal", "unstable", "ctrl", "reads", "writes", "stack", "push",
    "pull", "regs_out", "flags_out", "flags_in", "sp_in"} of opcode `op`."""
    r = role(op)
    ctrl = r.ctrl[0]
    return {
        "mnemonic": r.mn,
        "mode": r.mode,
        "illegal": op in ILLEGAL_OPCODES,
        "unstable": r.mn in UNSTABLE,
        "ctrl": ctrl,
        "reads": r.loads > 0,
        "writes": r.stores > 0,
        "stack": r.stack is not None or ctrl in STACKED,
        "push": r.stack == "push",
        "pull": r.stack == "pull",
        "regs_out": sorted(r.writes - FLAGS),
        "flags_out": sorted(r.writes & FLAGS),
        "flags_in": sorted(r.reads & FLAGS),
        "sp_in": "SP" in r.reads and r.stack is None and ctrl not in STACKED,
    }


def facts(ro):  # pylint: disable=too-many-branches
    """The lift-procedure facts an opcode with roles `ro` can produce."""
    out, ctrl = [], ro["ctrl"]
    if ro["writes"]:
        out.append("T1 code-cell writer")
    if ctrl in ("jmpind", "rts", "rti", "brk"):
        out.append("T1 computed transfer")
    if ctrl in ("jsr", "brk"):
        out.append("T2 call")
    if ctrl in ("rts", "rti"):
        out.append("T2 return")
    if "SP" in ro["regs_out"] and ctrl == "next" and not ro["stack"]:
        out.append("T2 stack switch")
    if ro["sp_in"]:
        out.append("T2 stack read")
    if ctrl in ("br", "jmp"):
        out.append("T4 back edge")
    if ctrl == "br":
        out.append("T5 condition on " + ro["flags_in"][0])
    if ro["flags_out"] and ctrl == "next":
        out.append("T5 sets " + "".join(ro["flags_out"]))
    if ro["push"] and ctrl == "next":
        out.append("T1 pushed data")
    if ro["pull"] and ctrl == "next":
        out.append("T2 pulled data")
    if "D" in ro["flags_in"] and not ro["stack"]:
        out.append("decimal")
    if ctrl == "jam":
        out.append("trap")
    if ctrl == "next" and not ro["writes"] and not ro["regs_out"] and not ro["stack"]:
        if MODE_LEN[ro["mode"]] > 1:
            out.append("skip")
    return out


def table():
    """{opcode: roles with "facts"} of all 256 opcodes."""
    out = {}
    for op in range(256):
        ro = roles(op)
        ro["facts"] = facts(ro)
        out[op] = ro
    return out


def main(argv=None):
    """CLI entry point: print each opcode's roles and facts."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.parse_args(argv)
    for op, ro in table().items():
        print(
            f"${op:02X} {ro['mnemonic']} {ro['mode']}: {', '.join(ro['facts']) or '-'}"
        )


if __name__ == "__main__":
    main()
