"""Lift executed instructions to C at the timed C64 CPU boundaries."""

from collections import defaultdict
import json
import multiprocessing
import os
from pathlib import Path
import string
import subprocess
from time import perf_counter

from deity_informant_6502.isa import OPCODES, bus_only, template
from jennings_handler import interrupt, run, sid_image

from sidlifter import runscope

ABI = """#pragma once
#include <stdint.h>

typedef struct {
  uint16_t pc;
  uint8_t a, x, y, sp, p;
} Registers;

typedef uint8_t (*Access)(void *, uint8_t, uint16_t, uint8_t);
enum { FETCH, LOAD, STORE, PULL, PUSH, READ };
uint32_t moses_step_v1(Registers *, uint8_t, void *, Access);
"""

OPS = {
    "INT_ADD": "+",
    "INT_SUB": "-",
    "INT_AND": "&",
    "INT_OR": "|",
    "INT_XOR": "^",
    "INT_LEFT": "<<",
    "INT_RIGHT": ">>",
    "INT_LESS": "<",
    "INT_LESSEQUAL": "<=",
    "INT_EQUAL": "==",
    "INT_NOTEQUAL": "!=",
}
BOUND = {
    ((1,), "id"): "lo",
    ((1, 2), "word"): "word",
    ((1,), "hi1"): "((lo + 1u) & 255u)",
    ((2,), "hi1"): "((hi + 1u) & 255u)",
}
REGS = ("a", "x", "y", "sp")
FLAGS = {8: 0, 9: 1, 10: 2, 11: 3, 13: 6, 14: 7}
STACK = {"PHA", "PLA", "PHP", "PLP"}


def _reg(index):
    if index in FLAGS:
        return f"((s->p >> {FLAGS[index]}) & 1u)"
    return f"s->{REGS[index]}"


def _input(var, binding):
    if binding:
        return BOUND[binding]
    space, index, _ = var
    if space == "u":
        return f"t{index}"
    if space == "r":
        return _reg(index)
    return f"{index}u"


def _expression(name, args, width, stack):
    if name == "LOAD":
        kind = "PULL" if stack else "LOAD"
        return f"bus(ctx, {kind}, {args[0]}, 0)"
    if name in ("COPY", "INT_ZEXT"):
        return args[0]
    if name == "INT_CARRY":
        return f"({args[0]} + {args[1]}) > {(1<<(8*width))-1}u"
    return f"{args[0]} {OPS[name]} {args[1]}"


def _body(op, inst):
    dummy = bus_only(inst.ops)
    stack = OPCODES[op][0] in STACK
    for i, (name, out, inputs) in enumerate(inst.ops):
        if i in dummy:
            continue
        args = [_input(v, inst.prov.get((i, j))) for j, v in enumerate(inputs)]
        if name == "STORE":
            kind = "PUSH" if stack else "STORE"
            yield f"bus(ctx, {kind}, {args[0]}, {args[1]});"
            continue
        expr = _expression(name, args, inputs[0][2], stack)
        space, index, width = out
        if space == "u":
            yield f"uint32_t t{index} = (uint{width*8}_t)({expr});"
        elif index in FLAGS:
            bit = FLAGS[index]
            yield f"s->p = (s->p & ~{1<<bit}u) | (({expr}) << {bit});"
        else:
            yield f"{_reg(index)} = (uint8_t)({expr});"


def _control(inst):
    kind = inst.ctrl[0]
    if kind == "br":
        _, flag, want = inst.ctrl
        yield f"if ({_reg(flag)} == {want}) {{"
        yield "  uint16_t target = next + (int8_t)lo;"
        yield "  cycles += 1 + ((next ^ target) >> 8 != 0);"
        yield "  next = target;"
        yield "}"
    elif kind == "jsr":
        yield "uint16_t ret = next - 1;"
        yield "bus(ctx, PUSH, 256 + s->sp--, ret >> 8);"
        yield "bus(ctx, PUSH, 256 + s->sp--, ret);"
        yield "next = word;"
    elif kind == "jmp":
        yield "next = word;"
    elif kind == "jmpind":
        yield "next = bus(ctx, READ, word, 0);"
        yield "next |= bus(ctx, READ, (word & 0xff00u) | ((word + 1) & 255u), 0) << 8;"
    elif kind in ("rts", "rti"):
        if kind == "rti":
            yield "s->p = bus(ctx, PULL, 256 + ++s->sp, 0);"
        yield "next = bus(ctx, PULL, 256 + ++s->sp, 0);"
        yield "next |= bus(ctx, PULL, 256 + ++s->sp, 0) << 8;"
        if kind == "rts":
            yield "++next;"
    elif kind != "next":
        raise ValueError(f"unsupported control transfer {kind}")


def _instruction(op):
    inst = template(op)
    yield f"uint16_t next = s->pc + {inst.len};"
    yield f"uint32_t cycles = {inst.cyc};"
    if inst.len > 1:
        yield "uint32_t lo = bus(ctx, FETCH, s->pc + 1, 0);"
    if inst.len > 2:
        yield "uint32_t hi = bus(ctx, FETCH, s->pc + 2, 0);"
        yield "uint32_t word = lo | (hi << 8);"
    if inst.pen and inst.pen[0] != "branch":
        index = "x" if inst.pen[0] == "ax" else "y"
        yield f"uint32_t index = s->{index};"
    yield from _body(op, inst)
    if inst.pen and inst.pen[0] != "branch":
        base = f"t{inst.pen[1]}" if inst.pen[0] == "iy" else "word"
        yield f"cycles += (({base} & 255u) + index) > 255u;"
    yield from _control(inst)
    yield "s->pc = next;"
    yield "return cycles;"


HEADER = frozenset(string.ascii_letters + string.digits + "_.-")


def source(fetches, header):
    """Group instruction sites by observed opcode sets, retaining live operand fetches."""
    if not header or not HEADER.issuperset(header):
        raise ValueError("expected a header filename")
    groups = defaultdict(list)
    for pc, ops in sorted(fetches.items()):
        groups[tuple(sorted(ops))].append(pc)
    lines = [
        f'#include "{header}"',
        "",
        "uint32_t moses_step_v1(Registers *s, uint8_t opcode, void *ctx, Access bus) {",
        "  switch (s->pc) {",
    ]
    for ops, pcs in groups.items():
        lines.extend(f"  case 0x{pc:04x}:" for pc in pcs)
        for op in ops:
            if template(op).ctrl[0] in ("brk", "jam") or op == 0x8B:
                continue
            mnemonic, mode = OPCODES[op]
            lines.append(f"    if (opcode == 0x{op:02x}) {{ /* {mnemonic} {mode} */")
            lines.extend("      " + line for line in _instruction(op))
            lines.append("    }")
        lines.append("    return 0;")
    return "\n".join(lines + ["  default: return 0;", "  }", "}", ""])


def workers():
    """The songs run at a time: one in a worker of a pool of tunes, else one per CPU."""
    return 1 if multiprocessing.parent_process() else len(os.sched_getaffinity(0))


def translate(raw, header, split, scope, keep, *, info_path):
    """A bounded translation shared by every song, including the boot driver."""
    img = sid_image(raw)
    songs = run.songs(img)
    asked = scope or runscope.Asked()
    if asked.mode == runscope.FOREVER and asked.calls is None:
        raise ValueError("interrupt playback requires a bounded scope")
    calls = seconds = None
    if asked.calls is None:
        seconds = {
            s: runscope.seconds(raw, s - 1, asked.hvsc, asked.limit) for s in songs
        }
        if None in seconds.values():
            raise ValueError("unlisted interrupt tune: supply --calls or --hvsc")
        mode, why = runscope.LENGTH, asked.source()
    else:
        held = runscope.held(asked, [(raw, s - 1) for s in songs])
        calls = dict(zip(songs, held.calls, strict=True))
        mode, why = held.mode, held.why
    start = perf_counter()
    ran = run.interrupt_fetches(
        img,
        calls=calls,
        seconds=seconds,
        workers=workers(),
        progress=True,
    )
    held = runscope.Held(mode, tuple(ran.calls.values()), why)
    c = source(ran.fetches, header)
    info = {
        "headers": dict.fromkeys(range(len(songs)), ABI),
        "scope": held.json(),
        "cycles": ran.cycles,
        "times": {"lift": perf_counter() - start},
        "traps": [],
        "overruns": [],
    }
    if keep is not None:
        keep.update(fetches=ran.fetches, scope=held)
    if info_path:
        Path(info_path).write_text(json.dumps(info), encoding="utf8")
    return ({Path(header).stem + ".c": c} if split else c), ABI, info


def verify(raw, paths, info, library):
    """Compile translated sites and compare full timed playback on the native machine."""
    subprocess.run(
        [
            os.getenv("CC", "cc"),
            "-std=c11",
            "-O2",
            "-fPIC",
            "-shared",
            *paths,
            "-o",
            library,
        ],
        check=True,
    )
    img = sid_image(raw)
    return {
        s: interrupt.verify_translation(img, s, n, library, True)
        for s, n in info["cycles"].items()
    }
