"""Print a discovery arm ID and optionally freeze its Stoneburner study plan."""

import argparse
from pathlib import Path

from stoneburner import decode, encode

from sidlifter.liftbundle import freeze, identity


def main(argv=None):
    """Use discovery's sample manifest before running the lift."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--calls", type=int, help="replay calls")
    parser.add_argument("--budget", type=int, default=1)
    parser.add_argument("--confirmation", action="store_true")
    parser.add_argument("--gates", type=Path, help="curated baseline gates.json")
    args = parser.parse_args(argv)
    manifest = decode(args.sample.read_bytes())
    if args.out:
        curated = decode(args.gates.read_bytes())["metrics"] if args.gates else ()
        plan = freeze(manifest, args.calls, args.budget, curated)
        if args.confirmation:
            plan["scope"] = "confirmation"
        with args.out.open("xb") as stream:
            stream.write(encode(plan))
    print(identity(manifest))


if __name__ == "__main__":
    main()
