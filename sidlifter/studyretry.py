"""Repeat the union of timed-out tunes under a common discovery harness."""

import argparse
import json
import os
from pathlib import Path
import subprocess

from tqdm import tqdm


def catalog(runs):
    """Retain both successes and failures opposite a timeout."""
    first = runs[0]
    files = {}
    for run in runs:
        if (run["scope"], run["calls"], run["selected"].keys()) != (
            first["scope"],
            first["calls"],
            first["selected"].keys(),
        ):
            raise ValueError("different samples or scopes")
        for key, row in run["selected"].items():
            if row.get("failure") == "timeout":
                files[key] = {
                    k: first["selected"][key][k] for k in ("path", "family", "variants")
                }
    if not files:
        raise ValueError("no timeouts")
    return {"files": files, "omitted": {}}


def command(args, image, run, dest, count):
    """Use the same source tree, wall budget, input catalog and worker limit."""
    cmd = [
        "docker",
        "run",
        "--rm",
        "--init",
        "-u",
        f"{os.getuid()}:{os.getgid()}",
        "-e",
        "HOME=/tmp",
        "-e",
        "OMP_NUM_THREADS=2",
        "-e",
        "OPENBLAS_NUM_THREADS=2",
        "-e",
        "MKL_NUM_THREADS=2",
        "-v",
        f"{args.source.resolve()}:/src:ro",
        "-v",
        f"{args.root.resolve()}:/hvsc:ro",
        "-v",
        f"{args.out.resolve()}:/output",
        "-w",
        "/src",
        image,
        "python3",
        "-m",
        "sidlifter.hvsc_discovery",
        "/hvsc",
        "--catalog",
        "/output/catalog.json",
        "--out",
        f"/output/{dest.name}",
        "--jobs",
        str(args.jobs),
        "--sample",
        str(count),
        "--timeout",
        str(args.timeout),
    ]
    if run.get("stages"):
        cmd.extend(["--stages", run["stages"]])
    if run["calls"]:
        cmd.extend(
            [
                "--calls",
                (
                    str(run["calls"])
                    if isinstance(run["calls"], int)
                    else ",".join(map(str, run["calls"]))
                ),
            ]
        )
    elif run["scope"]:
        cmd.extend(["--scope", run["scope"]])
    return cmd


def main(argv=None):
    """Create one matched retry directory per original run and check stack identity."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument(
        "--arm", nargs=2, action="append", required=True, metavar=("DIR", "IMAGE")
    )
    ap.add_argument("--source", type=Path, default=Path.cwd())
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300)
    args = ap.parse_args(argv)
    runs = [
        json.loads((Path(p) / "sample.json").read_text(encoding="utf-8"))
        for p, _ in args.arm
    ]
    plan = catalog(runs)
    args.out.mkdir(parents=True)
    (args.out / "catalog.json").write_text(json.dumps(plan), encoding="utf-8")
    for i, run in enumerate(tqdm(runs, desc="matched retries")):
        dest = args.out / str(i)
        cmd = command(args, args.arm[i][1], run, dest, len(plan["files"]))
        result = subprocess.run(cmd, check=False)
        path = dest / "sample.json"
        retry = json.loads(path.read_text(encoding="utf-8"))
        if (
            retry["lifter"] != run["lifter"]
            or retry["selected"].keys() != plan["files"].keys()
        ):
            raise ValueError("retry changed lifter or cohort")
        if result.returncode and retry.get("lifted") != 0:
            result.check_returncode()
        retry.update(timeout=args.timeout, jobs=args.jobs)
        path.write_text(json.dumps(retry, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
