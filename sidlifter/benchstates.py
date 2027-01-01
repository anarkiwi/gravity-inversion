"""Write a tune's start states as deity_informant_evidence's ``tools/learn_bench.py`` reads them.

``benchstates.py PSID... --out DIR``: per PSID file, ``DIR/<stem>.pkl`` holding
``{"states": [RAM after init, per song], "play": play address, "volatile": the C64's volatile
spans}``.
"""

import argparse
import pickle
import sys
from pathlib import Path

from tqdm import tqdm
from vagrant_moses.memmap import VOLATILE

from sidlifter.sidtrace import psid_parts
from sidlifter.transliterate import song_states


def doc(psid):
    """The learn_bench input of the PSID bytes ``psid``."""
    _, _, play, _ = psid_parts(psid)
    states = [s.memory for s in song_states(psid)]
    return {"states": states, "play": play, "volatile": list(VOLATILE)}


def main(argv=None):
    """CLI entry point: write each PSID's states under ``--out``."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psids", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    for path in tqdm(args.psids, desc="tunes", unit="tune"):
        (args.out / f"{path.stem}.pkl").write_bytes(
            pickle.dumps(doc(path.read_bytes()))
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
