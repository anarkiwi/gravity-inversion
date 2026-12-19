#!/bin/sh
# stackimage.sh AWHBITAHL TAG: the stack image TAG for tools/awstack.sh, this repository's
# pinned dependencies (the Dockerfile's deps stage, tagged TAG-deps) with the awhbitahl
# checkout AWHBITAHL built and installed over the pinned one (docker/stack.Dockerfile, on
# $STACK_CPUS build jobs, default 8). $GI_DOCKER_HOST, where set, is the Docker daemon used.
set -e
if [ -n "$GI_DOCKER_HOST" ]; then export DOCKER_HOST="$GI_DOCKER_HOST"; fi
A=$(cd "$1" && pwd)
G=$(cd "$(dirname "$0")/.." && pwd)
docker build --target deps -t "$2-deps" "$G"
docker build -f "$G/docker/stack.Dockerfile" --build-arg DEPS="$2-deps" \
  --build-arg JOBS="${STACK_CPUS:-8}" -t "$2" "$A"
