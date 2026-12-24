"""Generate a readable player alongside the exact compiler inputs."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from wayward_eagle import sidstate
from wayward_eagle.c import regions
from wayward_eagle.census import COGNITIVE, Unit, census
import branchroles

C64 = Path(__file__).resolve().parents[1] / "c64"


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


def emit(path, state=None):
    """Write the annotated player, accepting only non-regressing region rewrites."""
    include = [path.parent, C64]
    target = path.parent / "reading" / path.name
    target.parent.mkdir(exist_ok=True)
    with TemporaryDirectory() as tmp:
        candidate = Path(tmp) / path.name
        original = Unit(path, args=[f"-I{directory}" for directory in include])
        reduced = regions.rewrite(original.c)
        candidate.write_bytes(reduced)
        if reduced != original.c.text and costs(candidate, include) - costs(
            path, include
        ):
            candidate.write_bytes(original.c.text)
        view = annotated(candidate, state, include).decode()
        header = path.with_name(path.stem.removesuffix("_play") + ".h")
        symbols = header.read_text(encoding="utf8") if header.exists() else ""
        target.write_bytes(branchroles.rewrite(view, symbols)[0].encode())
    return target
