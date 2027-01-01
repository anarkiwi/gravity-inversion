"""Generated C of this repository's tunes and fuzz players, kept as a reference and diffed.

``gen OUT`` translates each tune of ``fixtures/`` and fuzz player seed (``.c``, ``.h``, ``info``
without timings); ``check WHEEL OUT [--ref REF]`` does so in a venv of the requirements with
``WHEEL`` as deity-informant, diffed against ``REF``; ``diff REF NEW`` diffs two outputs.
"""

import argparse
import concurrent.futures
import difflib
import json
import os
import pathlib
import subprocess
import sys
import tempfile

import numpy as np
from tqdm import tqdm

ROOT = pathlib.Path(__file__).resolve().parent.parent
TUNES = {
    "automatas": "Automatas.sid",
    "commando": "Hubbard_Rob_Commando.asm",
    "emomyst": "Emomyst.sid",
    "ghouls": "Ghouls_n_Ghosts.sid",
    "incoherent": "Incoherent_Nightmare_tune_2.sid",
}
SEEDS = range(3)
USAGE = """
  cgenref.py check main.whl out/ref                 # reference from main's wheel
  cgenref.py check new.whl out/new --ref out/ref
"""


def canonical(obj):  # pylint: disable=too-many-return-statements
    """JSON-ready ``obj``: mapping keys as strings, sets sorted, arrays as lists."""
    if isinstance(obj, dict):
        return {
            str(k): canonical(v)
            for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(obj, (set, frozenset)):
        return sorted((canonical(v) for v in obj), key=repr)
    if isinstance(obj, (list, tuple, range)):
        return [canonical(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, (bytes, bytearray)):
        return obj.hex()
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    return repr(obj)


def write(out, name, c, h, info):
    """``out/name.{c,h,json}``; ``info`` without its timings."""
    out.mkdir(parents=True, exist_ok=True)
    info = {k: v for k, v in info.items() if k not in ("times", "phase_times")}
    if isinstance(c, dict):
        c = "".join(f"/* {f} */\n{t}" for f, t in sorted(c.items()))
    (out / f"{name}.c").write_text(c, encoding="utf-8")
    (out / f"{name}.h").write_text(h, encoding="utf-8")
    text = json.dumps(canonical(info), indent=1, sort_keys=True)
    (out / f"{name}.json").write_text(text + "\n", encoding="utf-8")


def acme():
    """The ``jennings-acme`` of the running interpreter's environment, else PATH's."""
    own = pathlib.Path(sys.executable).with_name("jennings-acme")
    return str(own) if own.exists() else "jennings-acme"


def psid_of(case, fixtures, tmp):
    """PSID bytes of a tune or a ``fuzz:style:seed`` player."""
    from sidlifter import fuzzplayer  # pylint: disable=import-outside-toplevel

    tmp = pathlib.Path(tmp)
    if case.startswith("fuzz:"):
        _, style, seed = case.split(":")
        src = tmp / "p.asm"
        src.write_text(fuzzplayer.player(style, int(seed)), encoding="ascii")
    elif TUNES[case].endswith(".asm"):
        src = fixtures / TUNES[case]
    else:
        return (fixtures / TUNES[case]).read_bytes()
    subprocess.run([acme(), "-o", tmp / "p.sid", src], check=True, capture_output=True)
    return (tmp / "p.sid").read_bytes()


def gen_one(case, fixtures, out):
    """Translate one case with ``transliterate`` into ``out``."""
    from sidlifter import transliterate  # pylint: disable=import-outside-toplevel

    name = case.replace(":", "_")
    with tempfile.TemporaryDirectory() as tmp:
        psid = psid_of(case, fixtures, tmp)
    write(out, name, *transliterate.transliterate(psid, f"{name}.h"))
    return case


def cases():
    """Every tune and the first seeds of each fuzz player style."""
    from sidlifter import fuzzplayer  # pylint: disable=import-outside-toplevel

    return [*TUNES, *(f"fuzz:{s}:{n}" for s in fuzzplayer.STYLES for n in SEEDS)]


def gen(args):
    """Translate every case into ``args.out``."""
    out = pathlib.Path(args.out).resolve()
    fixtures = pathlib.Path(args.fixtures).resolve()
    todo = cases()
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        futs = [pool.submit(gen_one, c, fixtures, out / "gi") for c in todo]
        for f in tqdm(
            concurrent.futures.as_completed(futs), total=len(futs), desc="translate"
        ):
            f.result()
    return 0


def diff(ref, new, limit=40, glob="gi/*"):
    """Number of files matching ``glob`` differing between output directories ``ref`` and
    ``new``, a file only one holds included."""
    ref, new = pathlib.Path(ref), pathlib.Path(new)
    names = {p.relative_to(d) for d in (ref, new) for p in d.glob(glob) if p.is_file()}
    names = sorted(n for n in names if n.suffix in (".c", ".h", ".json"))
    bad = common = 0
    for n in tqdm(names, desc="diff"):
        a, b = ref / n, new / n
        if not (a.exists() and b.exists()):
            tqdm.write(f"{n}: only in {ref if a.exists() else new}")
            bad += 1
            continue
        common += 1
        if a.read_bytes() != b.read_bytes():
            bad += 1
            lines = difflib.unified_diff(
                a.read_text().splitlines(),
                b.read_text().splitlines(),
                str(a),
                str(b),
                lineterm="",
            )
            tqdm.write("\n".join(list(lines)[:limit]))
    print(f"{bad} differing of {common} common files")
    return bad


def check(args):
    """Generate in a venv under ``args.out`` of the requirements with ``args.wheel`` as
    deity-informant; diffed against ``args.ref`` when given."""
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    py = out / "venv" / "bin" / "python"
    if not py.exists():
        subprocess.run([sys.executable, "-m", "venv", out / "venv"], check=True)
    whl = str(pathlib.Path(args.wheel).resolve())
    pip = [py, "-m", "pip", "install", "-q", "--index-url", args.index_url]
    subprocess.run([*pip, "-r", ROOT / "requirements.txt"], check=True)
    subprocess.run([*pip, "--force-reinstall", "--no-deps", whl], check=True)
    rest = ["-j", str(args.jobs), "--fixtures", args.fixtures]
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    cmd = [py, "-m", "sidlifter.cgenref", "gen", str(out), *rest]
    subprocess.run(cmd, check=True, cwd=out, env=env)
    return min(diff(args.ref, out), 1) if args.ref else 0


def main(argv=None):
    """CLI entry point."""
    ap = argparse.ArgumentParser(
        description=__doc__, epilog=USAGE, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("gen", "check"):
        p = sub.add_parser(name)
        if name == "check":
            p.add_argument("wheel")
            p.add_argument("--ref", help="reference output directory to diff against")
            p.add_argument("--index-url", default="https://pypi.org/simple")
        p.add_argument("out")
        p.add_argument("--fixtures", default=str(ROOT / "fixtures"))
        p.add_argument("-j", "--jobs", type=int, default=8)
    p = sub.add_parser("diff")
    p.add_argument("ref")
    p.add_argument("new")
    args = ap.parse_args(argv)
    if args.cmd == "diff":
        return min(diff(args.ref, args.new), 1)
    return gen(args) if args.cmd == "gen" else check(args)


if __name__ == "__main__":
    sys.exit(main())
