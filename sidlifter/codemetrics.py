"""Code metrics of a generated translation, the `codemetrics` metric (docs/codemetrics.md).

Per tune: its code's LZMA bytes, alone and over a hand rewrite's (information); the share of
its code in repeated opcode sequences (redundancy); and the lift's artifact bytes per
instruction the original's play executes (lift), in total and per owners.py class.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import lzma
import math
import multiprocessing
import os
import pathlib
import shutil

import numpy as np
from deity_informant_evidence.coverage import EXEC
from deity_informant_analysis.flow.graph import LEN
from elftools.elf.elffile import ELFFile
from tqdm import tqdm

from sidlifter import (
    owners,
    prgsize,
)
from sidlifter.constructs import ROOT, run
from sidlifter.liftcheck import units
from sidlifter.tablecompare import cflags_tune
from sidlifter.transliterate import compile_prg

#: Opcodes per sequence counted as repeated (docs/codemetrics.md, *Redundancy*).
NGRAM = 8
#: The LZMA settings of every compressed size.
FILTERS = ({"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME},)
#: The artifact classes of the lift's bytes: owners.py's, and bytes no marker names.
LIFT = (*owners.ARTIFACTS, "unmarked")
#: The granularity, and the least, of a tolerance from measured spread.
STEP = 0.005
OUT = ROOT / "out" / "codemetrics"
HAND_ENV = "CODEMETRICS_HAND"
EMPTY = '#include "driver.h"\nvoid tune_init(uint8_t s) { (void)s; }\nvoid tune_play(void) {}\n'
#: The runtime functions counted as code: the player is inlined into `main`.
KEPT = frozenset(("main",))


def compressed(data):
    """LZMA bytes of `data` at the fixed `FILTERS`, with no container."""
    return len(lzma.compress(bytes(data), format=lzma.FORMAT_RAW, filters=FILTERS))


def functions(elf):
    """[(name, address, size)] of the sized function symbols in `.text` of `elf`."""
    with open(elf, "rb") as f:
        e = ELFFile(f)
        text = e.get_section_by_name(".text")
        lo, hi = text["sh_addr"], text["sh_addr"] + text["sh_size"]
        return sorted(
            (s.name, s["st_value"], s["st_size"])
            for s in e.get_section_by_name(".symtab").iter_symbols()
            if s["st_info"]["type"] == "STT_FUNC"
            and s["st_size"]
            and lo <= s["st_value"] < hi
        )


def code(elf, skip):
    """[uint8 array]: the bytes of each `.text` function of `elf` not named in `skip`."""
    with open(elf, "rb") as f:
        text = ELFFile(f).get_section_by_name(".text")
        base, data = text["sh_addr"], np.frombuffer(text.data(), np.uint8)
    return [
        data[a - base : a - base + n]
        for name, a, n in functions(elf)
        if name not in skip
    ]


def opcodes(chunk):
    """(opcodes, instruction lengths) of a linear sweep of `chunk`; a last instruction the
    chunk cuts short keeps the bytes it has."""
    ops, lens, i = [], [], 0
    while i < len(chunk):
        n = int(LEN[chunk[i]])
        ops.append(int(chunk[i]))
        lens.append(min(n, len(chunk) - i))
        i += n
    return np.array(ops, np.int16), np.array(lens, np.int64)


def redundancy(chunks, n=NGRAM):
    """The share of the bytes of `chunks` (functions' bytes) in instructions inside a sequence
    of `n` opcodes found more than once over all of them; no sequence crosses a chunk.
    """
    return covered([opcodes(c) for c in chunks], n)


def covered(swept, n):
    """`redundancy` of `swept`, each function's (opcodes, lengths)."""
    total = sum(int(lens.sum()) for _, lens in swept)
    long = [(ops, lens) for ops, lens in swept if len(ops) >= n]
    if not total or not long:
        return 0.0
    windows = np.concatenate(
        [np.lib.stride_tricks.sliding_window_view(ops, n) for ops, _ in long]
    )
    _, inverse, counts = np.unique(
        windows, axis=0, return_inverse=True, return_counts=True
    )
    repeated, at, hit_bytes = counts[inverse.ravel()] > 1, 0, 0
    for ops, lens in long:
        w = len(ops) - n + 1
        edge = np.zeros(len(ops) + 1, np.int64)
        starts = np.flatnonzero(repeated[at : at + w])
        np.add.at(edge, starts, 1)
        np.add.at(edge, starts + n, -1)
        hit_bytes += int(lens[np.cumsum(edge[:-1]) > 0].sum())
        at += w
    return hit_bytes / total


def sweep(chunks, ns, seed=0):
    """{n: (redundancy, that of the same functions with their instructions shuffled)} of
    `chunks` for each sequence length of `ns`: the second the repeats chance gives."""
    swept, rng = [opcodes(c) for c in chunks], np.random.default_rng(seed)
    shuffled = []
    for ops, lens in swept:
        order = rng.permutation(len(ops))
        shuffled.append((ops[order], lens[order]))
    return {n: (covered(swept, n), covered(shuffled, n)) for n in ns}


def runtime(out, flags=()):
    """The `.text` function names, less `KEPT`, of a player that does nothing built under
    `out` as the translation is."""
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "empty.c").write_text(EMPTY, encoding="utf-8")
    prg = compile_prg([out / "empty.c"], "empty", flags)
    return frozenset(name for name, _, _ in functions(f"{prg}.elf")) - KEPT


def executed(tune):
    """The original's instructions that the play calls of `tune`'s constructs.json execute."""
    _, _, play, starts = run(tune, init=False)
    return sum(1 for a in starts if play.flags[a] & EXEC)


def build_hand(src, out, flags):
    """The ELF of the hand rewrite in `src`, copied into `out` and built there."""
    out = pathlib.Path(out)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(
        src, out, ignore=shutil.ignore_patterns("*.bc", "*.prg", "*.elf", "*.o")
    )
    return pathlib.Path(f"{compile_prg(units(out), 'hand', flags)}.elf")


def lift(own, insns):
    """({class: artifact bytes per executed original instruction} of ownership `own`, and
    their sum as "total"; the instructions' own bytes per executed instruction)."""
    by = dict.fromkeys(LIFT, 0)
    for (f, _), n in own.items():
        if f != "6502":
            by[f if f in owners.ARTIFACTS else "unmarked"] += n
    out = {k: v / insns for k, v in by.items()}
    out["total"] = sum(by.values()) / insns
    return out, sum(n for (f, _), n in own.items() if f == "6502") / insns


def measure(  # pylint: disable=too-many-arguments
    tune, out, hand=None, insns=None, lifted=None, *, ns=()
):
    """The metrics of `tune` built under `out` by $CC; `hand` its hand rewrite's directory
    (None: no information), `insns` its `executed` count, `lifted` its `translation`, `ns`
    the sequence lengths of a redundancy `sweep`."""
    out = pathlib.Path(out)
    flags = ("-g", *cflags_tune(tune))
    rt = runtime(out / "empty", flags)
    _, own, elf = owners.build(tune, out / "gen", flags, lifted)
    gen = code(elf, rt)
    insns = insns or executed(tune)
    artifacts, per = lift(own, insns)
    found = {
        "code": int(sum(len(c) for c in gen)),
        "compressed": compressed(np.concatenate(gen)),
        "redundancy": redundancy(gen),
        "executed": insns,
        "insn": per,
        "lift": artifacts,
        "sweep": {"generated": sweep(gen, ns)},
    }
    if hand is not None:
        mine = code(build_hand(pathlib.Path(hand), out / "hand", flags), rt)
        found["hand"] = {
            "code": int(sum(len(c) for c in mine)),
            "compressed": compressed(np.concatenate(mine)),
            "redundancy": redundancy(mine),
        }
        found["sweep"]["hand"] = sweep(mine, ns)
        found["information"] = found["compressed"] / found["hand"]["compressed"]
    return found


def keys(tune, found):
    """The ratchet's `{key: value}` of `tune`'s metrics `found`."""
    out = {
        f"{tune}:compressed": found["compressed"],
        f"{tune}:redundancy": round(found["redundancy"], 4),
        f"{tune}:insn": round(found["insn"], 4),
    }
    if "information" in found:
        out[f"{tune}:information"] = round(found["information"], 4)
    for k, v in found["lift"].items():
        out[f"{tune}:lift" if k == "total" else f"{tune}:lift:{k}"] = round(v, 4)
    return out


def spreads(runs):
    """{key: (max - min) / min} over `runs` ({label: {key: value}}): 0 where every run
    agrees, inf where the least is 0 and they do not."""
    out = {}
    for k in sorted(set().union(*runs.values())):
        vals = np.array([r[k] for r in runs.values() if k in r], float)
        lo, hi = vals.min(), vals.max()
        out[k] = 0.0 if hi == lo else float((hi - lo) / lo) if lo else float("inf")
    return out


def tolerances(spread, values, step=STEP):
    """{key: tolerance} of every key nonzero in `values`: its `spread` rounded up to `step`,
    at least `step`; a key valued 0 has none, so any growth of it fails."""
    return {
        k: (
            spread[k]
            if math.isinf(spread[k])
            else round(math.ceil(max(spread[k], step) / step - 1e-9) * step, 6)
        )
        for k, v in sorted(values.items())
        if v
    }


def table(found):
    """Markdown rows of `{tune: metrics}`."""
    head = [
        "Tune",
        "code",
        "compressed",
        "redundancy",
        "hand code",
        "hand compressed",
        "hand redundancy",
        "information",
        "executed",
        "insn B/insn",
        "lift B/insn",
        *(f"{k} B/insn" for k in LIFT),
    ]
    rows = ["| " + " | ".join(head) + " |", "|---" * len(head) + "|"]
    for tune, r in found.items():
        hand = r.get("hand")
        cells = [
            tune,
            str(r["code"]),
            str(r["compressed"]),
            f"{r['redundancy']:.3f}",
            *(
                (
                    str(hand["code"]),
                    str(hand["compressed"]),
                    f"{hand['redundancy']:.3f}",
                )
                if hand
                else ("-", "-", "-")
            ),
            f"{r['information']:.3f}" if hand else "-",
            str(r["executed"]),
            f"{r['insn']:.2f}",
            f"{r['lift']['total']:.2f}",
            *(f"{r['lift'][k]:.2f}" for k in LIFT),
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return rows


def sweep_table(found):
    """Markdown rows of the redundancy sweeps of `{tune: metrics}`: real and shuffled."""
    rows = ["| Tune | code | n | redundancy | shuffled |", "|---|---|---|---|---|"]
    for tune, r in found.items():
        for which, by in r["sweep"].items():
            for n, (real, chance) in by.items():
                rows.append(f"| {tune} | {which} | {n} | {real:.3f} | {chance:.3f} |")
    return rows


def compilers(specs):
    """{label: $CC} of `LABEL=CC` arguments."""
    out = {}
    for s in specs:
        label, sep, cc = s.partition("=")
        if not sep or not label or not cc:
            raise ValueError(f"{s}: expected LABEL=CC")
        out[label] = cc
    return out


def hand_dir(hand, tune):
    """`tune`'s hand rewrite under `hand`, or None where there is none."""
    if hand is None:
        return None
    d = pathlib.Path(hand) / tune
    return d if d.is_dir() else None


def noise(tunes, ccs, out, hand):
    """({label: {tune: metrics}}, {key: spread}) of each tune built by each compiler of `ccs`
    ({label: $CC}) under `out`/label."""
    runs, found, cc0 = {}, {}, os.environ.get("CC")
    try:
        with tqdm(total=len(tunes) * len(ccs), desc="noise", unit="build") as progress:
            for tune in tunes:
                lifted, insns = owners.translation(tune), executed(tune)
                for label, cc in ccs.items():
                    os.environ["CC"] = cc
                    r = measure(
                        tune, out / label / tune, hand_dir(hand, tune), insns, lifted
                    )
                    found.setdefault(label, {})[tune] = r
                    runs.setdefault(label, {}).update(keys(tune, r))
                    progress.update()
    finally:
        if cc0 is None:
            os.environ.pop("CC", None)
        else:
            os.environ["CC"] = cc0
    return found, spreads(runs)


def measure_all(tunes, args):
    """Measure each tune in its own build directory, preserving command-line order."""
    work = {t: (t, args.out / t, hand_dir(args.hand, t)) for t in tunes}
    jobs = min(args.jobs, len(work), len(os.sched_getaffinity(0)))
    if jobs <= 1:
        return {
            t: measure(*work[t], ns=args.sweep)
            for t in tqdm(work, desc="codemetrics", unit="tune")
        }
    found = {}
    with ProcessPoolExecutor(jobs, multiprocessing.get_context("forkserver")) as pool:
        pending = {
            pool.submit(measure, *values, ns=args.sweep): t
            for t, values in work.items()
        }
        for job in tqdm(
            as_completed(pending), total=len(work), desc="codemetrics", unit="tune"
        ):
            found[pending[job]] = job.result()
    return {t: found[t] for t in work}


def main(argv=None):
    """CLI entry point: print the ratchet's `{key: value}` as JSON, a table, or each
    compiler's metrics with every key's spread."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tunes", nargs="*", help="default: every generated tune")
    ap.add_argument(
        "--hand",
        default=os.environ.get(HAND_ENV),
        help=f"hand rewrites as DIR/<tune>/ (default ${HAND_ENV}; none: no information)",
    )
    ap.add_argument("--out", default=OUT, type=pathlib.Path, help="build directory")
    ap.add_argument(
        "-j",
        "--jobs",
        default=1,
        type=lambda value: (
            len(os.sched_getaffinity(0)) if value == "auto" else int(value)
        ),
        help="concurrent tune builds (default 1, auto uses available CPUs; serial for --cc)",
    )
    ap.add_argument("--table", action="store_true", help="markdown table")
    ap.add_argument(
        "--sweep",
        type=lambda v: [int(x) for x in v.split(",")],
        default=[],
        metavar="N,N,...",
        help="markdown table of redundancy at these sequence lengths, and by chance",
    )
    ap.add_argument(
        "--cc",
        action="append",
        default=[],
        metavar="LABEL=CC",
        help="measure under each compiler: its metrics and every key's spread",
    )
    ap.add_argument(
        "--tolerance",
        action="store_true",
        help="with --cc: the [metric.tolerance] lines of the spreads",
    )
    args = ap.parse_args(argv)
    tunes = args.tunes or [d.name for d in prgsize.generated(ROOT / "tunes")]
    if args.cc:
        found, spread = noise(tunes, compilers(args.cc), args.out, args.hand)
        if args.tolerance:
            first = next(iter(found.values()))
            values = {k: v for t, r in first.items() for k, v in keys(t, r).items()}
            for k, v in tolerances(spread, values).items():
                print(f'"{k}" = {v}')
            return 0
        if args.table:
            for label, f in found.items():
                print(f"\n{label}\n\n" + "\n".join(table(f)))
            return 0
        print(json.dumps({"metrics": found, "spread": spread}, indent=1))
        return 0
    found = measure_all(tunes, args)
    if args.sweep:
        print("\n".join(sweep_table(found)))
        return 0
    if args.table:
        print("\n".join(table(found)))
        return 0
    flat = {k: v for t, r in found.items() for k, v in keys(t, r).items()}
    print(json.dumps(flat, indent=1))
    return 0


if __name__ == "__main__":
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ.setdefault(var, "2")
    raise SystemExit(main())
