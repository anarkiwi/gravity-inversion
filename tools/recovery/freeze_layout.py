"""Export independent case labels and declaration metadata for local tests."""

from hashlib import sha256
import json
from pathlib import Path
import re

from tqdm import tqdm

ROOT = Path("out")
STUDY = ROOT / "layout-study"
SNAPSHOT = ROOT / "families"


def declarations(source, header, annotations):
    """Collect known declarations for labelled symbols only."""
    sizes = {
        k: int(v, 0)
        for k, v in re.findall(r"^#define (\w+) (0x[\dA-F]+|\d+)$", header, re.M)
    }
    arrays = dict(re.findall(r"^uint8_t (\w+)\[(\d+)\]", source, re.M))
    mutable = set(arrays)
    arrays.update(
        (k, len(values.split(",")))
        for k, values in re.findall(
            r"^static const uint8_t (\w+)\[\] = \{([^{}]+)\};", source, re.M
        )
    )
    scalars = set(re.findall(r"^(?:static )?uint8_t (\w+)(?: =|;)", source, re.M))
    writable = set(re.findall(r"^#define (\w+) \(\(uint8_t \*\)", header, re.M))
    writable.update(re.findall(r"^\s*uint8_t (\w+)\[\w+_LEN\]", header, re.M))
    result = {}
    for key in annotations["names"]:
        base = annotations.get("aliases", {}).get(key, key)
        count = sizes.get(base + "_LEN", arrays.get(key, 1 if key in scalars else None))
        if count is None:
            continue
        result[key] = {
            "type": "uint8_t",
            "count": int(count),
            "origin": sizes.get(base + "_ORG"),
            "writable": key in writable or key in scalars or key in mutable,
        }
    return result


def freeze_case(row, review, folder):
    """Keep record fields in known order and preserve low/high orientation."""
    names = row["names"]
    symbol = {role: key for key, role in names.items()}
    if len(symbol) != len(names):
        raise ValueError("ambiguous role")
    fields = {}
    cursors = {}
    records = {}
    for record, items in row["records"].items():
        records[record] = [symbol[item] for item in items["fields"]]
        fields.update((symbol[key], key) for key in items["fields"])
        cursors.update((symbol[key], key) for key in items["cursors"])
    for group in review["groups"] + review["pairs"] + review.get("lane_groups", []):
        if (
            len(group) < 2
            or not set(group) <= names.keys()
            or len(set(group)) != len(group)
        ):
            raise ValueError(group)
    raw = [(folder / file).read_bytes() for file in ("lift.c", "lift.h")]
    types = declarations(*(s.decode("ascii") for s in raw), {**review, "names": names})
    tables = [n for n in names if re.fullmatch(r"table\d+|O\d+_\d+|K\d+", n)]
    if (
        not (set(tables) | set(cursors) | set(fields) - set(review["constants"]))
        <= types.keys()
    ):
        raise ValueError("missing type")
    return {
        **review,
        "names": names,
        "cursors": cursors,
        "fields": fields,
        "records": records,
        "types": types,
        "tables": tables,
        "sha256": dict(
            zip(("lift.c", "lift.h"), [sha256(data).hexdigest() for data in raw])
        ),
    }


def freeze():
    """Build a reproducible snapshot without using any recognizer."""
    labels = json.loads((STUDY / "review.json").read_bytes())
    report = json.loads((SNAPSHOT / "results.json").read_bytes())
    result = {}
    for prefix, review in tqdm(labels.items(), unit="case"):
        (folder,) = SNAPSHOT.glob(prefix + "*/before")
        row = report[review["family"]]
        result[folder.parent.name] = freeze_case(row, review, folder)
    (STUDY / "expected.json").write_text(
        json.dumps(result, separators=(",", ":")) + "\n", encoding="ascii"
    )


if __name__ == "__main__":
    freeze()
