"""Compare ordinary and matched-inlining GCC objects using identical source names."""

from pathlib import Path
import json
import subprocess
import sys
from tqdm import tqdm


def build(source, root, dest):
    """Include local headers and retain relocations in raw object comparisons."""
    subprocess.run(
        [
            "gcc",
            "-O2",
            "-DCGEN_HOST",
            "-Ic64",
            f"-I{root}",
            "-x",
            "c",
            "-c",
            "-",
            "-o",
            dest,
        ],
        input=source,
        check=True,
    )
    sizes = subprocess.check_output(["size", dest], text=True).splitlines()[1].split()
    return dest.read_bytes(), dict(zip(("text", "data", "bss"), map(int, sizes[:3])))


def check(root, dest):
    """Change only the original private handlers' inlining policy in the control."""
    cases = json.loads((dest / "groups.json").read_text())
    matches = {key: g for key, g in cases.items() if g}
    report = {}
    for key, groups in tqdm(matches.items(), unit="player"):
        path = dest / key
        source = (root / key / "lift.c").read_bytes()
        candidate = (path / "lift.c").read_bytes()
        inline = source
        for rows in groups.values():
            for row in rows:
                name = row["member"].encode() + b"("
                inline = inline.replace(
                    b"static void " + name,
                    b"__attribute__((always_inline)) static inline void " + name,
                )
        old, a = build(source, root / key, path / "ordinary.o")
        control, b = build(inline, root / key, path / "inline.o")
        new, c = build(candidate, path, path / "shared.o")
        report[key] = {
            "ordinary": a,
            "inline": b,
            "shared": c,
            "identical": old == new,
            "same_policy": control == new,
        }
    (dest / "objects.json").write_text(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    result = check(*map(Path, sys.argv[1:]))
    sys.exit(int(not all(r["same_policy"] for r in result.values())))
