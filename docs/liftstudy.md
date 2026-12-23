# Paired lift studies

Treat the installed stack as a candidate. Change one lifting rule, keep the player
sample and evaluator fixed, and score every tune against the current leader.
Each round either advances that leader or records what blocked the change.
The result selects a candidate for validation. It does not change production pins.

## Collect

Use the dependency image with HVSC mounted at /hvsc. Keep all outputs under
out/ because snapshots and reports contain tune data. Use a fresh arm directory
per configuration. This example isolates table detection.

    for tables in none detected; do
        python3 tools/hvsc_discovery.py /hvsc --catalog out/catalog.json \
            --sample 16 --seed 1 --folds 5 --fold 0 --jobs 8 --calls 100 \
            --stages "$tables" --out "out/$tables" || exit 1
    done
    python3 tools/liftstudy.py out/none out/detected --jobs 8 --json out/study.json

The sampler rotates across SIDId families and then variants within families.
Keep a separate fold for confirmation. After choosing a candidate, repeat
the baseline and that candidate on fold 1 without tuning on those results.
Remove --calls for the default all-calls proof. A bounded experiment only
supports claims over its recorded calls. Full snapshots require play routines.
Compact discovery runs can be rescored without full stage attribution.

For a new rule, run discovery with that stack, then append its directory
to the study command after the previous candidates. Rescore all arms under
one evaluator. Use identical worker resources and timeouts. Legacy manifests
may omit timeout and default all-calls evidence. The study rejects incomplete
runs, different content IDs, family or variant changes, incompatible scope
and conflicting recorded timeouts.

## Decide

* The JSON indexes arms from zero. Each round gives its incoming base and
  signed per-tune changes. Negative is better. Losing a lift counts as a
  regression even if another family starts lifting. Failures on both sides
  stay in the manifests. Only paired successes contribute quality deltas.
* A leader must improve at least one coordinate without worsening any.
  Coordinates include function census totals and defect classes, opacity,
  traps, overruns, unbounded accesses, unmirrored stores and unknown access.
  Gain and cost counts describe changed coordinates. They are never summed
  into a score. A large family cannot buy a regression on another player.
* Discovery sites are diagnostic. More precise provenance can expose new
  sites. Inspect changes by kind and reason, representative why chains and
  the first changed stage. A representative site need not itself be new.
  Use the arm's discovery.json and [triage](triage-tools.md) for every site.
* Against the final leader, group gains by the set of candidates achieving
  them. Intersect their regressions. A common cost is unavoidable **among
  those candidates**. One candidate provides a tradeoff hypothesis. Look for
  recurrence across independent implementations. Priorities rank same-tune
  gain/cost pairs by distinct family count and retain witness IDs. A timeout
  elsewhere is a coverage blocker, never a local metric contradiction.
* Use the first differing stage and function PCs to [reduce](reduce.md) a
  witness. Design a change that removes the shared cause, rerun the same
  sample and check whether the conflict disappears. Avoid relaxing budgets
  to manufacture an improvement.

## Validate

In a clean checkout of each candidate with its dependencies, run
`sh tools/studygate.sh out/ARM` before scoring. This runs the repository gate
including SID comparison, variant tests, table checks, liftcheck and readability,
plus the PRG ratchet. A successful run attaches the curated PRG sizes and
code metrics under the matching lifter stamp. Use fresh builds when changing
TABLES. Gate data must cover every arm or none, with identical metric keys.
A failed gate disqualifies that build for release. An ungated study is
exploratory. Even a passing curated gate does not verify playback of the
sampled HVSC files. Treat snapshots as trusted local inputs because the
provenance tools can load pickles.
