"""Ask one narrow question of a PSID on a stack; the answer is the exit status.

ask.py SID QUESTION [--stack CMD] [--unlike CMD] [--cost] [--snapshot DIR]: exits 0 where
the answer is yes, 1 where no, 2 where the question could not be asked, and prints one line
saying what was found; `CMD` runs the question under another install (docs/reduce.md).
"""

import argparse
import importlib
import json
import pathlib
import pickle
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from functools import cached_property

from awhbitahl import runfacts, synth, synthdomain
from cloudchaymber.isa import OPCODES

import reduce
import runscope
import transliterate

YES, NO, UNASKED = 0, 1, 2
#: A question: its name, colon-separated arguments, origin, threshold and expected value.
QUESTION = re.compile(
    r"(?P<name>[a-z-]+)(?::(?P<args>[^@>=]*))?(?:@(?P<origin>\w+))?"
    r"(?:>=(?P<least>\d+))?(?:=(?P<value>[\w-]+))?"
)
#: The calls of play ``open`` runs unless the question names a number.
OPEN_CALLS = 1 << 18
#: The outcomes of a side that are no asymmetry: taken, or proven not to be.
PROVEN = ("closed", "unreachable")
#: The strictness levels of ``stray-read``: what is tested, against which reads.
LEVELS = ("pointer", "reach", "base", "site")


class Unasked(Exception):
    """A question that could not be asked of the tune."""


@dataclass(frozen=True)
class Asked:
    """A parsed question: its `name`, `args`, `origin`, `least` and `value`."""

    name: str
    args: tuple = ()
    origin: str = None
    least: int = 1
    value: str = None

    @classmethod
    def parse(cls, text):
        """The question `text` spells; :class:`Unasked` where it is not one."""
        m = QUESTION.fullmatch(text)
        if m is None or m["name"] not in QUESTIONS:
            raise Unasked(f"no such question: {text}")
        args = tuple(a for a in (m["args"] or "").split(":") if a)
        return cls(m["name"], args, m["origin"], int(m["least"] or 1), m["value"])

    def arg(self, i, default=None):
        """Argument `i`, `default` where the question has fewer."""
        return self.args[i] if i < len(self.args) else default

    def addresses(self, i):
        """The addresses argument `i` lists, comma-separated; None where it is absent."""
        return (
            None if self.arg(i) is None else {int(a, 0) for a in self.arg(i).split(",")}
        )


def stack_has(module, name):
    """Attribute `name` of awhbitahl's `module`; :class:`Unasked` where the stack lacks it."""
    try:
        return getattr(importlib.import_module(f"awhbitahl.{module}"), name)
    except (ImportError, AttributeError) as e:
        raise Unasked(f"the stack has no {module}.{name}") from e


def hexes(addrs, most=6):
    """`addrs` as ``$XXXX``, ascending, the first `most`."""
    addrs = sorted(addrs)
    more = f" and {len(addrs) - most} more" if len(addrs) > most else ""
    return " ".join(f"${a:04X}" for a in addrs[:most]) + more


class Stack:
    """What the installed stack gives of one PSID, each stage computed when first asked."""

    def __init__(self, psid, scope=None):
        self.psid, self.scope = psid, scope

    @cached_property
    def play(self):
        """Play's entry."""
        return transliterate.psid_parts(self.psid)[2]

    @cached_property
    def states(self):
        """The start state of each song."""
        return transliterate.song_states(self.psid)

    @cached_property
    def held(self):
        """The scope the facts hold over (`transliterate.play_scope` of the scope asked)."""
        return transliterate.play_scope(self.states, self.psid, scope=self.scope)

    @cached_property
    def facts(self):
        """Play's certified facts from the song states; an :class:`Unproven` it raises."""
        try:
            return transliterate.play_facts(self.states, self.play, self.held)
        except runfacts.Unproven as e:
            return e

    @property
    def song(self):
        """The certified facts; :class:`Unasked` where certification refuses."""
        if isinstance(self.facts, runfacts.Unproven):
            raise Unasked(f"refused: {self.facts}")
        return self.facts

    @cached_property
    def lifted(self):
        """``(synthesized, info, error)`` of one lift: synth's call recorded as it runs
        (:attr:`synthesized`), the lift's `info`, and what the lift raised after synth ran.
        """
        real, closing, closings, seen = (
            synth.synth,
            getattr(synth, "Closing", None),
            [],
            [],
        )

        def record(*args, **kw):
            seen.append((real(*args, **kw), kw))
            return seen[-1][0]

        def note(*args):
            closings.append(closing(*args))
            return closings[-1]

        synth.synth = record
        if closing is not None:
            synth.Closing = note
        info = error = None
        try:
            info = transliterate.transliterate(self.psid, "ask.h", scope=self.scope)[2]
        except Exception as e:  # pylint: disable=broad-exception-caught
            if not seen:
                raise
            error = e
        finally:
            synth.synth = real
            if closing is not None:
                synth.Closing = closing
        if not seen:
            return None, info, error
        got, kw = seen[0]
        return (got, kw, closed_closings(got, closings)), info, error

    @cached_property
    def synthesized(self):
        """``(got, kwargs, closings)``: synth's result as the lift calls it, its bounds and
        the :class:`~awhbitahl.synthcopies.Closing` of each side a run closed that the
        result holds closed (:func:`closed_closings`)."""
        found = self.lifted[0]
        if found is None:
            raise Unasked("the lift ran no synth")
        return found

    @cached_property
    def domain(self):
        """synth's :class:`~awhbitahl.synthdomain.Domain` of the song set."""
        _, kw, _ = self.synthesized
        bounds = {k: v for k, v in kw.items() if k != "quiet"}
        memories = [s.memory for s in self.states]
        return synthdomain.domain(
            memories, self.song, transliterate.VOLATILE, self.play, **bounds
        )

    @cached_property
    def info(self):
        """The lift's `info`, from the same lift as :attr:`synthesized`."""
        _, info, error = self.lifted
        if error is not None:
            raise error
        return info


def closed_closings(got, closings):
    """The `closings` of the sides synth's result `got` holds closed, the last built of
    each: synth keeps only its last pass's sides, a closing of an earlier pass is gone.
    """
    if got is None:
        return []
    closed = {(s.branch, s.target) for s in got.sides if s.outcome == "closed"}
    last = {tuple(c.side): c for c in closings if tuple(c.side) in closed}
    return list(last.values())


def counterpart(image, closed, side):
    """The side to ask :func:`~awhbitahl.synthcopies.copy_of` for where `side` (``(branch,
    target)``) of another branch is the copy's side corresponding to `closed`: of a relative
    branch the one the same displacement on, of a transfer with an absolute or indirect
    operand (several targets from one site) the one to the same target, asked at the closed
    side's displacement; None where `side` does not correspond."""
    (b0, t0), (b1, t1) = closed, side
    if b0 == b1 or image[b0] != image[b1]:
        return None
    if OPCODES.get(image[b0], ("", ""))[1] == "rel":
        return side if (t1 - b1) & 0xFFFF == (t0 - b0) & 0xFFFF else None
    return (b1, (b1 + t0 - b0) & 0xFFFF) if t1 == t0 else None


def snapshot(stack, out):
    """Write the stages of `stack` to directory `out` for the stack's own tools: the
    certified ``facts.pkl``, synth's ``synth.pkl`` and, where deity-informant gives
    ``cgen.info_json``, the lift's ``info.json``; the names written."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "facts.pkl").write_bytes(pickle.dumps(stack.song))
    done = ["facts.pkl"]
    if stack.synthesized[0] is not None:
        (out / "synth.pkl").write_bytes(pickle.dumps(stack.synthesized[0]))
        done.append("synth.pkl")
    info_json = getattr(transliterate.cgen, "info_json", None)
    if info_json is not None:
        (out / "info.json").write_text(json.dumps(info_json(stack.info)), "utf-8")
        done.append("info.json")
    return done


def ask_open(stack, q):
    """No whole-state repeat of play within the calls named, from some song's state."""
    calls = int(q.arg(0, str(OPEN_CALLS)), 0)
    run = reduce.measure(reduce.Tune.parse(stack.psid), reduce.Caps(calls=calls))
    if run is None:
        raise Unasked("the tune does not run")
    return not run.closed, f"{run.calls} calls over {len(run.states)} states", run.calls


def ask_count(stack, q):
    """A count of some state's certificate record reaches the threshold."""
    key = q.arg(0)
    found = [c[key] for c in stack.song.certificates if key in c]
    if not found:
        raise Unasked(f"no certificate holds {key}")
    most = max(v if isinstance(v, (int, float)) else len(v) for v in found)
    return most >= q.least, f"{key} {most}", most


def ask_form(stack, q):
    """Some instruction is proven by the route named."""
    routes = sorted(set(stack.song.proven.values()))
    return q.arg(0) in routes, f"routes {' '.join(routes)}", None


def ask_refused(stack, q):
    """Certification refuses, with the reason named where one is."""
    if not isinstance(stack.facts, runfacts.Unproven):
        return False, "certified", None
    return q.arg(0, "") in str(stack.facts), f"refused: {stack.facts}", None


def ask_fact(stack, q):
    """The facts hold an executed instruction, or a load or store of an address at one."""
    kind, pc, addr = q.arg(0), int(q.arg(1), 0), q.arg(2)
    song = stack.song
    both = [song] if q.origin == "song" else [song, stack.synthesized[0].facts]
    held = []
    for facts in both:
        if kind == "executed":
            held.append(pc in facts.executed)
        else:
            at = facts.accesses.get((pc, kind == "store"), ())
            held.append(bool(at) if addr is None else int(addr, 0) in at)
    yes = held[-1] and not held[0] if q.origin == "synthetic" else any(held)
    return (
        yes,
        f"song {held[0]}" + (f" synthetic {held[-1]}" if len(held) > 1 else ""),
        None,
    )


def ask_side(stack, q):
    """synth's outcome of the side named is the one given."""
    branch, target = (int(a, 0) for a in q.arg(0).split("-"))
    for side in stack.synthesized[0].sides:
        if (side.branch, side.target) == (branch, target):
            return side.outcome == q.value, f"{side.outcome}: {side.why[:80]}", None
    raise Unasked(f"no side ${branch:04X}-${target:04X}")


def ask_varied_unproven(stack, q):
    """A synthetic run changes a byte only an unproven store writes."""
    got, only = stack.synthesized[0], q.addresses(0)
    bad = set().union(*stack_has("synth", "unproven")(stack.song, got).values())
    hit = {loc for run in got.runs for loc, _, _ in run.changed if loc in bad}
    hit = hit if only is None else hit & only
    return (
        bool(hit),
        f"varied {hexes(hit) or 'none'} of {len(bad)} unproven",
        len(got.sides),
    )


def ask_stray_read(stack, q):
    """A ``(zp),Y`` load of the synthetic facts reads outside the song set's reads:
    ``pointer`` (the default) at an address outside what songs read through that pointer
    and through a pointer value no song uses at that load (a pointer that advances through
    song data, or a read past a terminator through a song's own pointer, is the
    original's); ``reach``, ``base`` and ``site`` hold the address or base alone."""
    level, only = q.arg(0, LEVELS[0]), q.addresses(1)
    if level not in LEVELS:
        raise Unasked(f"no such level: {level}")
    image, song = stack.states[0].memory, stack.song
    hit = {}
    for (pc, store, _), pairs in stack.synthesized[0].facts.bases.items():
        indirect = OPCODES.get(image[pc], ("", ""))[1] == "indy"
        if store or not indirect or (only is not None and pc not in only):
            continue
        reach = stack.domain.reach.get(synthdomain.base_key(image, pc), frozenset())
        if level == "pointer":
            used = {
                base & 0xFFFF
                for (at, stored, _), seen in song.bases.items()
                if at == pc and not stored
                for base, _ in seen
            }
            read = {
                (base + y) & 0xFFFF
                for base, y in pairs
                if (base + y) & 0xFFFF not in reach and base & 0xFFFF not in used
            }
            reach = frozenset()
        else:
            if level == "site":
                reach = song.accesses.get((pc, False), frozenset())
            read = {
                base & 0xFFFF if level == "base" else (base + y) & 0xFFFF
                for base, y in pairs
            }
        if read - reach:
            hit[pc] = read - reach
    text = "; ".join(
        f"${pc:04X} reads {hexes(at, 3)}" for pc, at in sorted(hit.items())[:4]
    )
    return bool(hit), f"{level}: {text or 'none'}", len(stack.synthesized[0].sides)


def ask_copy_asymmetry(stack, q):
    """A side a run closed has a copy whose corresponding side (:func:`counterpart`) is
    neither closed nor proven unreachable, said with the chain's instructions the copy
    repeats; with sides named (``BRANCH-TARGET``, or a branch for any target), both are
    among them."""
    copy_of = stack_has("synthcopies", "copy_of")
    got, _, closings = stack.synthesized
    image = stack.states[0].memory
    only = None if q.arg(0) is None else q.arg(0).split(",")
    only = only and {tuple(int(a, 0) for a in side.split("-")) for side in only}

    def named(side):
        return only is None or side in only or side[:1] in only

    hit = set()
    for closing in closings:
        for side in got.sides:
            other = (side.branch, side.target)
            if side.outcome in PROVEN or not (named(closing.side) and named(other)):
                continue
            asked = counterpart(image, tuple(closing.side), other)
            copy = None if asked is None else copy_of(image, closing, asked)
            if copy is not None:
                span = copy[1]
                n = sum(p in span for p in closing.path)
                hit.add((*closing.side, *other, side.outcome, n, span.start))
    text = "; ".join(
        f"${a:04X}-${b:04X} closed, ${c:04X}-${d:04X} {how} "
        f"(copy of {n} instruction{'s' * (n != 1)} from ${lo:04X})"
        for a, b, c, d, how, n, lo in sorted(hit)[:4]
    )
    return bool(hit), text or "none", len(got.sides)


def ask_lift_count(stack, q):
    """The lift's `info` holds at least the threshold of the entries named."""
    found = stack.info.get(q.name)
    if found is None:
        raise Unasked(f"the lift reports no {q.name}")
    n = found if isinstance(found, int) else len(found)
    return n >= q.least, f"{q.name} {n}", n


#: Every question by name; a new question is an entry here.
QUESTIONS = {
    "open": ask_open,
    "count": ask_count,
    "form": ask_form,
    "refused": ask_refused,
    "fact": ask_fact,
    "side": ask_side,
    "varied-unproven": ask_varied_unproven,
    "stray-read": ask_stray_read,
    "copy-asymmetry": ask_copy_asymmetry,
    "unbounded": ask_lift_count,
    "unmirrored": ask_lift_count,
}


def answer(stack, text):
    """``(status, line, cost)`` of question `text` asked of `stack` (:class:`Stack`)."""
    try:
        q = Asked.parse(text)
        yes, found, cost = QUESTIONS[q.name](stack, q)
    except Unasked as e:
        return UNASKED, f"unasked {text}: {e}", None
    except Exception as e:  # pylint: disable=broad-exception-caught
        return UNASKED, f"unasked {text}: {type(e).__name__}: {e}", None
    return (YES if yes else NO), f"{'yes' if yes else 'no'} {text}: {found}", cost


def calls_of(calls):
    """``--calls``' parsed value as the counts it lists."""
    return (calls,) if isinstance(calls, int) else calls


def scope_of(stack):
    """The scope `stack`'s facts held, for reading; ``unknown`` where it has none."""
    try:
        return stack.held.line()
    except Exception:  # pylint: disable=broad-exception-caught
        return runscope.spell(None)


def remote(command, args, plain=False):
    """The exit status of the command line `args` asked again under stack `command`,
    `plain` without its cost and snapshot."""
    rest = [__file__, str(args.sid), args.question]
    rest += ["--scope", args.scope] if args.scope else []
    rest += ["--calls", ",".join(map(str, calls_of(args.calls)))] if args.calls else []
    rest += ["--hvsc", args.hvsc] if args.hvsc else []
    rest += ["--cost"] if args.cost and not plain else []
    rest += ["--snapshot", str(args.snapshot)] if args.snapshot and not plain else []
    line = f"{command} {' '.join(shlex.quote(a) for a in rest)}"
    return subprocess.run(line, shell=True, check=False).returncode


def here(args):
    """The exit status of the command line `args` on the installed stack."""
    stack = Stack(args.sid.read_bytes(), runscope.asked(args))
    status, line, cost = answer(stack, args.question)
    print(f"{line}; scope {scope_of(stack)}", flush=True)
    if args.snapshot:
        try:
            snapshot(stack, args.snapshot)
        except Exception as e:  # pylint: disable=broad-exception-caught
            print(f"no snapshot: {type(e).__name__}: {e}", file=sys.stderr)
            return UNASKED
    if args.cost and cost is not None:
        print(f"reduce-cost: {cost}", flush=True)
    return status


def main(argv=None):
    """Answer the command line's question; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("sid", type=pathlib.Path)
    p.add_argument("question", help=", ".join(QUESTIONS))
    p.add_argument("--stack", help="command that runs python in another install")
    p.add_argument("--unlike", help="a stack command under which the answer must be no")
    p.add_argument("--cost", action="store_true", help="print the count as reduce-cost")
    p.add_argument(
        "--snapshot", type=pathlib.Path, help="directory for the stages' files"
    )
    runscope.arguments(p)
    args = p.parse_args(argv)
    status = remote(args.stack, args) if args.stack else here(args)
    if status != YES or not args.unlike:
        return status
    other = remote(args.unlike, args, plain=True)
    return YES if other == NO else NO if other == YES else UNASKED


if __name__ == "__main__":
    sys.exit(main())
