"""Generate a readable player alongside the exact compiler inputs."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from c_clearly.c import regions
from c_clearly.census import COGNITIVE, Unit, census

from sidlifter import branchroles
from sidlifter.recovery.pipeline import recover
from sidlifter.sidanalysis import sidstate

C64 = Path(__file__).resolve().parent / "c64"


def costs(path, include):
    """Bound each census class separately, including both opacity components."""
    report = census(path, include)
    counts = Counter(s.cls for s in report.sites if s.cls != COGNITIVE)
    counts[COGNITIVE] = sum(report.complexity.values())
    counts["locals"] = sum(report.locals.values())
    counts["size"] = max(report.statements.values(), default=0)
    return counts


def annotated(path, state, include):
    """Resolve split storage in the same translation unit as play."""
    args = [f"-I{directory}" for directory in include]
    play = path.read_bytes()
    if state and state.exists():
        path = path.with_name("combined.c")
        path.write_bytes(play + b"\n" + state.read_bytes())
    unit = Unit(path, args=args)
    if not any(fn.decl.name == "cgen_play" for fn in unit.functions):
        return play
    _, report = sidstate.recover(unit)
    text = sidstate.annotate(unit, report)
    return b"\n".join(text.split(b"\n")[: play.count(b"\n") + 1])


def simplify(path, candidate, include):
    """Keep region changes only when every measured cost holds."""
    original = Unit(path, args=[f"-I{directory}" for directory in include])
    reduced = regions.rewrite(original.c)
    candidate.write_bytes(reduced)
    if reduced != original.c.text and costs(candidate, include) - costs(path, include):
        candidate.write_bytes(original.c.text)


def emit(path, state=None, info=None):
    """Write a reading pair while leaving the compiler inputs untouched; ``info`` the lift's."""
    target = path.parent / "reading" / path.name
    target.parent.mkdir(exist_ok=True)
    header = path.with_name(path.stem.removesuffix("_play") + ".h")
    symbols = header.read_text(encoding="utf8") if header.exists() else ""
    with TemporaryDirectory() as tmp:
        include = [Path(tmp), path.parent, C64]
        candidate = Path(tmp) / path.name
        generated = bool(
            symbols and f'#include "{header.name}"' in path.read_text(encoding="utf8")
        )
        original = path
        if generated:
            body, symbols, _ = recover(path, info=info)
            original = Path(tmp) / "recovered.c"
            original.write_text(body, encoding="utf8")
            (Path(tmp) / header.name).write_text(symbols, encoding="utf8")
        simplify(original, candidate, include)
        view = annotated(candidate, state, include)
        if generated:
            (target.parent / header.name).write_text(symbols, encoding="utf8")
        else:
            view = branchroles.rewrite(view.decode(), symbols)[0].encode()
        target.write_bytes(view)
    return target
