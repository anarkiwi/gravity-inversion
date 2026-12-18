"""Ask one narrow question of a PSID on a stack; the answer is the exit status.

ask.py SID QUESTION [--stack CMD] [--cost] [--snapshot DIR]: exits 0 where the answer is
yes, 1 where no, 2 where the question could not be asked, and prints one line saying what was
found; `CMD` runs the same question under another install (docs/reduce.md#questions).
"""

import argparse
import importlib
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
import transliterate

YES, NO, UNASKED = 0, 1, 2
#: A question: its name, colon-separated arguments, origin, threshold and expected value.
QUESTION = re.compile(
    r"(?P<name>[a-z-]+)(?::(?P<args>[^@>=]*))?(?:@(?P<origin>\w+))?"
    r"(?:>=(?P<least>\d+))?(?:=(?P<value>[\w-]+))?"
)
#: The calls of play ``open`` runs unless the question names a number.
OPEN_CALLS = 1 << 18
#: The strictness levels of ``stray-read``: what is tested, against which reads.
LEVELS = ("reach", "base", "site")


class Unasked(Exception):
    """A question that could not be asked of the tune."""


class _Synthesized(Exception):
    """Carries synth's arguments and result out of the lift that called it."""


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

    def __init__(self, psid):
        self.psid = psid

    @cached_property
    def play(self):
        """Play's entry."""
        return transliterate.psid_parts(self.psid)[2]

    @cached_property
    def states(self):
        """The start state of each song."""
        return transliterate.song_states(self.psid)

    @cached_property
    def facts(self):
        """Play's certified facts from the song states; an :class:`Unproven` it raises."""
        try:
            return transliterate.play_facts(self.states, self.play)
        except runfacts.Unproven as e:
            return e

    @property
    def song(self):
        """The certified facts; :class:`Unasked` where certification refuses."""
        if isinstance(self.facts, runfacts.Unproven):
            raise Unasked(f"refused: {self.facts}")
        return self.facts

    @cached_property
    def synthesized(self):
        """``(got, kwargs, closings)``: synth's result as the lift calls it, its bounds and
        the :class:`~awhbitahl.synthcopies.Closing` of each side a run closed; the lift
        stops there."""
        real, closing, closings = synth.synth, getattr(synth, "Closing", None), []

        def grab(*args, **kw):
            raise _Synthesized(real(*args, **kw), kw)

        def note(*args):
            closings.append(closing(*args))
            return closings[-1]

        synth.synth = grab
        if closing is not None:
            synth.Closing = note
        try:
            transliterate.transliterate(self.psid, "ask.h")
        except _Synthesized as e:
            return (*e.args, closings)
        finally:
            synth.synth = real
            if closing is not None:
                synth.Closing = closing
        raise Unasked("the lift ran no synth")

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
        """The lift's `info`."""
        return transliterate.transliterate(self.psid, "ask.h")[2]


def snapshot(stack, out):
    """Write the stages of `stack` to directory `out` for the stack's own tools: the
    certified ``facts.pkl``, synth's ``synth.pkl`` and, where deity-informant gives
    ``cgen.info_json``, the lift's ``info.json``; the names written."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "facts.pkl").write_bytes(pickle.dumps(stack.song))
    (out / "synth.pkl").write_bytes(pickle.dumps(stack.synthesized[0]))
    done = ["facts.pkl", "synth.pkl"]
    info_json = getattr(transliterate.cgen, "info_json", None)
    if info_json is not None:
        (out / "info.json").write_text(info_json(stack.info), "utf-8")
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
    """A ``(zp),Y`` load of the synthetic facts reads outside the song set's reads."""
    level, only = q.arg(0, LEVELS[0]), q.addresses(1)
    if level not in LEVELS:
        raise Unasked(f"no such level: {level}")
    image, song = stack.states[0].memory, stack.song
    hit = {}
    for (pc, store, _), pairs in stack.synthesized[0].facts.bases.items():
        indirect = OPCODES.get(image[pc], ("", ""))[1] == "indy"
        if store or not indirect or (only is not None and pc not in only):
            continue
        if level == "site":
            reach = song.accesses.get((pc, False), frozenset())
        else:
            reach = stack.domain.reach.get(synthdomain.base_key(image, pc), frozenset())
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
    """A side a run closed has a copy that is not closed, whatever the copy's target."""
    copy_of = stack_has("synthcopies", "copy_of")
    got, _, closings = stack.synthesized
    image, only = stack.states[0].memory, q.addresses(0)
    hit = set()
    for closing in closings:
        for side in got.sides:
            pair = {closing.side[0], side.branch}
            if side.outcome == "closed" or (only is not None and not pair & only):
                continue
            there = (side.branch + closing.side[1] - closing.side[0]) & 0xFFFF
            if copy_of(image, closing, (side.branch, there)) is not None:
                hit.add((closing.side[0], side.branch, side.outcome))
    text = "; ".join(
        f"${a:04X} closed, ${b:04X} {how}" for a, b, how in sorted(hit)[:4]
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


def main(argv=None):
    """Answer the command line's question; the exit status."""
    p = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    p.add_argument("sid", type=pathlib.Path)
    p.add_argument("question", help=", ".join(QUESTIONS))
    p.add_argument("--stack", help="command that runs python in another install")
    p.add_argument("--cost", action="store_true", help="print the count as reduce-cost")
    p.add_argument(
        "--snapshot", type=pathlib.Path, help="directory for the stages' files"
    )
    args = p.parse_args(argv)
    if args.stack:
        rest = [
            __file__,
            str(args.sid),
            args.question,
            *(["--cost"] if args.cost else []),
            *(["--snapshot", str(args.snapshot)] if args.snapshot else []),
        ]
        line = f"{args.stack} {' '.join(shlex.quote(a) for a in rest)}"
        return subprocess.run(line, shell=True, check=False).returncode
    stack = Stack(args.sid.read_bytes())
    status, line, cost = answer(stack, args.question)
    print(line)
    if args.snapshot:
        try:
            snapshot(stack, args.snapshot)
        except Exception as e:  # pylint: disable=broad-exception-caught
            print(f"no snapshot: {type(e).__name__}: {e}", file=sys.stderr)
            return UNASKED
    if args.cost and cost is not None:
        print(f"reduce-cost: {cost}")
    return status


if __name__ == "__main__":
    sys.exit(main())
