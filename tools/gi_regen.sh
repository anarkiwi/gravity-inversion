#!/bin/sh
# Regenerate a gravity-inversion checkout's readability C with the wayward-eagle checkout WE's:
# gi_regen.sh GI_CHECKOUT OUT_DIR [TARGET...]  (python from $PY, default $WE/out/venv/bin/python)
set -e
we=${WE:?WE: a wayward-eagle checkout}
gi=$(cd "$1" && pwd); out=$(mkdir -p "$2" && cd "$2" && pwd); shift 2
py=${PY:-$we/out/venv/bin/python}
cd "$gi"
OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=tools \
  "$py" tools/readability.py --out "$out" "$@" 2>&1 | grep -v -e pymp -e rmtree -e Traceback -e '^  ' -e '^OSError' || true
