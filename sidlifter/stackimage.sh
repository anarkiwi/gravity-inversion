#!/bin/sh
# stackimage.sh EVIDENCE TAG: the stack image TAG for sidlifter/awstack.sh, this repository's
# pinned dependencies (the Dockerfile's deps stage, tagged TAG-deps) with the deity-informant-evidence
# checkout EVIDENCE built and installed over the pinned one (docker/stack.Dockerfile).
set -e
if [ -n "$GI_DOCKER_HOST" ]; then export DOCKER_HOST="$GI_DOCKER_HOST"; fi
A=$(cd "$1" && pwd)
G=$(cd "$(dirname "$0")/.." && pwd)
docker build --target deps -t "$2-deps" "$G"
docker build -f "$G/docker/stack.Dockerfile" --build-arg DEPS="$2-deps" \
  -t "$2" "$A"
