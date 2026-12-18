#!/bin/sh
# awstack.sh AWHBITAHL CMD...: CMD in the stack image ($IMAGE, default gi-reg:aw080b) with the
# awhbitahl checkout AWHBITAHL (its native module built) first on PYTHONPATH, this repository
# mounted at its own path; the ROM cache is $ROMCACHE (default out/romcache). CMD is stopped
# inside the container after $STACK_TIMEOUT seconds (default 50), on $STACK_CPUS CPUs (default 2).
# $GI_DOCKER_HOST, where set, is the Docker daemon used (as DOCKER_HOST) in place of the local one.
set -e
if [ -n "$GI_DOCKER_HOST" ]; then export DOCKER_HOST="$GI_DOCKER_HOST"; fi
A=$(cd "$1" && pwd); shift
G=$(cd "$(dirname "$0")/.." && pwd)
R=${ROMCACHE:-$G/out/romcache}
mkdir -p "$R"
exec docker run --rm --cpus "${STACK_CPUS:-2}" -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -e OMP_NUM_THREADS=2 -e MKL_NUM_THREADS=2 -e OPENBLAS_NUM_THREADS=2 \
  -e VAGRANT_MOSES_ROMCACHE="$R" -e C64_ROMS="$R" -e PYTHONPATH="$A:$G/tools" \
  -v "$A:$A:ro" -v "$G:$G" -v "$R:$R" -w "$G" "${IMAGE:-gi-reg:aw080b}" \
  timeout "${STACK_TIMEOUT:-50}" "$@"
