#!/bin/sh
# The merge gate: lint, check (every tune's and song's replay), tablecompare, test (song
# variants replayed in their song set), and the readability and PRG budgets against
# AGAINST (default origin/main); each step's log in out/gate-STEP.log.
A=${1:-origin/main}
mkdir -p out
step() { n=$1; shift; "$@" > out/gate-$n.log 2>&1 && echo "$n OK" || { echo "$n FAIL"; fail=1; }; }
fail=0
step lint make lint
step check make check
step tablecompare python3 tools/tablecompare.py commando automatas ghouls incoherent emomyst --modes detected,oracle --jobs 5
step test make test
tail -3 out/gate-test.log
step read make readability AGAINST=$A
step prg make prg AGAINST=$A
exit $fail
