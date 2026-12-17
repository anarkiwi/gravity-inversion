#!/bin/sh
# Run tools/reduce_bench.py in gravity-inversion's deps image (the captured calls hold
# deity-informant nodes) with the wayward-eagle checkout WE (its tools/reduce_bench.py):
# reduce_bench.sh CAPROOT OUT TUNE... [--repeat N]; OUT receives each call's C under OUT/<tune>.
set -e
CAP=$(realpath "$1"); OUT=$(realpath -m "$2"); shift 2
WE=${WE:?WE: a wayward-eagle checkout}
mkdir -p "$OUT"
docker run --rm -v "$CAP":/cap:ro -v "$WE":/we:ro -v "$WE/tools":/tools:ro -v "$OUT":/out -u "$(id -u):$(id -g)" \
  -e HOME=/tmp -e PYTHONPATH=/we -w /cap "${IMAGE:-gi-deps-main:latest}" \
  python3 /tools/reduce_bench.py --out /out "$@"
