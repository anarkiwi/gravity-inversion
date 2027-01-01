#!/bin/sh
# Attach curated validation and paired size metrics to a discovery arm.
set -eu
arm=${1:?supply a discovery directory}
test -f "$arm/sample.json"
rm -f "$arm/gates.json"
TABLES=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("stages") or "detected")' "$arm/sample.json")
export TABLES
make gate prg AGAINST="${AGAINST:-origin/main}"
python3 -m sidlifter.codemetrics > "$arm/codemetrics.json"
python3 -m sidlifter.prgsize > "$arm/prg.json"
python3 - "$arm" <<'PY'
import json
import sys
from pathlib import Path

arm = Path(sys.argv[1])
stamp = Path("out/gate-lifter.log").read_text()
if json.loads((arm / "sample.json").read_text())["lifter"] != stamp:
    sys.exit("different lifter from discovery")
metrics = json.loads((arm / "codemetrics.json").read_text())
for tune, size in json.loads((arm / "prg.json").read_text()).items():
    metrics[f"{tune}:prg"] = size
(arm / "gates.json").write_text(json.dumps({"metrics": metrics, "lifter": stamp}))
PY
