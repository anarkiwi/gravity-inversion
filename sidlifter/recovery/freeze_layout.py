"""Export independent case labels and declaration metadata for local tests."""

from hashlib import sha256
import json
from pathlib import Path

from tqdm import tqdm

from sidlifter.csyntax import PARSER, addressed, blocks, defines, numbered
from sidlifter.recovery.layout_types import declare, integers, pointer

ROOT = Path("out")
STUDY = ROOT / "layout-study"
SNAPSHOT = ROOT / "families"


def declarations(source, header, annotations):
    """Collect known declarations for labelled symbols only."""
    sizes = integers(header)
    root = PARSER.parse(source.replace("CGEN_STORAGE", "").encode()).root_node
    known = {k: v for k, v in declare(root, sizes) if v["type"] == "uint8_t"}
    writable = {k for k, v in known.items() if v["writable"]} | blocks(header)
    views = {k: pointer(body) for k, body in defines(header).items()}
    writable.update(k for k, v in views.items() if v and v.cast and not v.cast.const)
    result = {}
    for key in annotations["names"]:
        base = annotations.get("aliases", {}).get(key, key)
        count = sizes.get(base + "_LEN", known.get(key, {}).get("count"))
        if count is None:
            continue
        result[key] = {
            "type": "uint8_t",
            "count": int(count),
            "origin": sizes.get(base + "_ORG"),
            "writable": key in writable,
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
    tables = [n for n in names if numbered(n, "table", "K") or addressed(n, "O")]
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
