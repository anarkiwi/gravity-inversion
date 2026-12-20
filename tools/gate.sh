#!/bin/sh
# The merge gate: lint, check (every tune's and song's replay), tablecompare, test (song
# variants replayed in their song set), liftcheck of each curated tune (no unbounded access),
# and the readability and code-metrics budgets against AGAINST (default origin/main). The lifter is the
# one installed, its versions and sources in out/gate-lifter.log; each step's log in
# out/gate-STEP.log.
A=${1:-origin/main}
TUNES="commando automatas ghouls incoherent emomyst"
mkdir -p out
step() { n=$1; shift; "$@" > out/gate-$n.log 2>&1 && echo "$n OK" || { echo "$n FAIL"; fail=1; }; }
fail=0
PYTHONPATH=tools python3 tools/lifterstamp.py out/gate-lifter.log && cat out/gate-lifter.log
step lint make lint
step check make check
step tablecompare python3 tools/tablecompare.py $TUNES --modes detected,oracle --jobs 5
step test make test
tail -3 out/gate-test.log
for t in $TUNES; do
  step liftcheck-$t make -C tunes/$t liftcheck
  tail -n 20 out/gate-liftcheck-$t.log | grep -E "^unbounded|^unmirrored"
done
step read make readability AGAINST=$A
step codemetrics make codemetrics AGAINST=$A
exit $fail
