"""Run the generic pass first, then compare it to the frozen oracle."""

from collections import Counter
import hashlib
import json
from pathlib import Path
from tqdm import tqdm
from sidlifter import (
    accessors,
    csyntax,
)
from sidlifter.recovery.derive_layout import derive
from sidlifter.recovery.initial import rewrite
from sidlifter.recovery.layout_oracle import load, score

LABELS = Path(__file__).resolve().parents[2] / "tests/layout_labels"
STUDY = Path("out/layout-study")
RAW = Path("out/frozen/math16-test")
ARCHIVE = Path("out/hvsc-10k/run")


def inputs(folder):
    """Read exactly the C and header pair."""
    return tuple(
        (folder / name).read_text(encoding="ascii") for name in ("lift.c", "lift.h")
    )


def translate(value, names):
    """Relabel a report after the inference pass."""
    if isinstance(value, dict):
        return {names.get(k, k): translate(v, names) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [translate(v, names) for v in value]
    return names.get(value, value)


def generated(name, arrays=None):
    """Whether the lifter numbered or addressed this name."""
    return (
        csyntax.state_array(name, arrays)
        or csyntax.numbered(name, "table", "K", "rv", "v", "stream_pos_")
        or csyntax.addressed(name, *"SVOKR")
        or csyntax.numbered(name.partition("_")[0], "f")
    )


def disguised(source, header, arrays=None):
    """Alpha-rename globals and helpers without knowing which roles they have."""
    found = sorted(n for n in csyntax.names(source) if generated(n, arrays))
    replacements = {name: f"z{i}" for i, name in enumerate(found)}
    new = {
        name + suffix: z + suffix
        for name, z in replacements.items()
        for suffix in ("", "_ORG", "_LEN", "_INIT", "_ADC", "_SBC")
    }
    return translate(
        derive(csyntax.rename(source, new), csyntax.rename(header, new)),
        {v: k for k, v in replacements.items()},
    )


def evaluate(cases=None, raw=RAW, study=STUDY):
    """Compare rewritten, raw and anonymized variants with identical labels."""
    results = {}
    study.mkdir(parents=True, exist_ok=True)
    labels = study / "expected.json"
    for case, expected in tqdm(
        load(labels if labels.exists() else LABELS / "expected.json").items(),
        unit="layout",
    ):
        arrays = accessors.state(accessors.beside(raw / case / "lift.c"))
        src, hdr = (
            inputs(cases / case)
            if cases
            else rewrite(*inputs(raw / case), arrays=arrays)
        )
        for name, body in zip(("lift.c", "lift.h"), (src, hdr)):
            if hashlib.sha256(body.encode()).hexdigest() != expected["sha256"][name]:
                raise ValueError(name)
        original = derive(*inputs(raw / case))
        aliases = {b: a for a, b in expected.get("aliases", {}).items()}
        results[case] = {
            k: score(expected, v)
            for k, v in (
                ("input", derive(src, hdr)),
                ("raw", translate(original, aliases)),
                ("renamed", disguised(src, hdr, arrays)),
            )
        }
    (study / "scores.json").write_text(json.dumps(results, indent=2), encoding="ascii")
    return results


def archive():
    """Only positive bindings can be assessed in the partial archive snapshot."""
    labels = STUDY / "archive-labels.json"
    previous = load(labels if labels.exists() else LABELS / "archive-labels.json")
    results = {}
    counts = Counter()
    for key, meta in tqdm(previous.items(), unit="lift"):
        actual = derive(*inputs(ARCHIVE / key))
        expected = set(meta["cursors"])
        found = set(actual["cursors"])
        results[key] = {
            "matched": sorted(found & expected),
            "missing": sorted(expected - found),
            "other": sorted(found - expected),
            "related_only": {
                n: actual["related_stores"][n]
                for n in sorted(expected - found)
                if n in actual["related_stores"]
            },
        }
        counts[meta["family"], "labelled"] += len(expected)
        counts[meta["family"], "matched"] += len(found & expected)
        counts[meta["family"], "others"] += len(found - expected)
    (STUDY / "archive.json").write_text(json.dumps(results, indent=2), encoding="ascii")
    print(counts)
    return results


if __name__ == "__main__":
    evaluate()
    if ARCHIVE.is_dir():
        archive()
